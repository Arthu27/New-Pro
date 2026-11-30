// Host and child for a fixed synthetic isolation probe. No project input is accepted.
using System;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Runtime.InteropServices;
using System.Security.AccessControl;
using System.Security.Principal;
using System.Text;
using System.Threading;

class IsolationProbe {
    [StructLayout(LayoutKind.Sequential)]
    struct Startup {
        public int Size;
        public IntPtr Reserved, Desktop, Title;
        public int X, Y, Width, Height, CharsX, CharsY, Fill, Flags;
        public short Show, Reserved2;
        public IntPtr Data, Input, Output, Error, Attributes;
    }
    [StructLayout(LayoutKind.Sequential)]
    struct ProcessInfo { public IntPtr Process, Thread; public int Pid, Tid; }
    [StructLayout(LayoutKind.Sequential)]
    struct Capabilities { public IntPtr Sid, Sids; public uint Count, Reserved; }
    [StructLayout(LayoutKind.Sequential)]
    struct Limits {
        public long ProcessTime, JobTime;
        public uint Flags;
        public UIntPtr Min, Max;
        public uint ProcessCount;
        public UIntPtr Affinity;
        public uint Priority, Scheduling;
        public ulong Read, Write, Other, ReadBytes, WriteBytes, OtherBytes;
        public UIntPtr ProcessMemory, JobMemory, PeakProcess, PeakJob;
    }
    [StructLayout(LayoutKind.Sequential)]
    struct Accounting {
        public long User, Kernel, PeriodUser, PeriodKernel;
        public uint Faults, Total, Active, Terminated;
    }
    [DllImport("userenv.dll", CharSet=CharSet.Unicode)]
    static extern int CreateAppContainerProfile(string name, string display, string description, IntPtr groups, uint count, out IntPtr sid);
    [DllImport("userenv.dll", CharSet=CharSet.Unicode)]
    static extern int DeleteAppContainerProfile(string name);
    [DllImport("advapi32.dll")] static extern IntPtr FreeSid(IntPtr sid);
    [DllImport("kernel32.dll", SetLastError=true)]
    static extern bool InitializeProcThreadAttributeList(IntPtr list, int count, int flags, ref IntPtr size);
    [DllImport("kernel32.dll", SetLastError=true)]
    static extern bool UpdateProcThreadAttribute(IntPtr list, uint flags, IntPtr key, IntPtr value, IntPtr size, IntPtr previous, IntPtr returned);
    [DllImport("kernel32.dll")] static extern void DeleteProcThreadAttributeList(IntPtr list);
    [DllImport("kernel32.dll", CharSet=CharSet.Unicode, SetLastError=true)]
    static extern bool CreateProcess(string exe, StringBuilder args, IntPtr processSecurity, IntPtr threadSecurity,
        bool inherit, uint flags, IntPtr environment, string directory, ref Startup startup, out ProcessInfo pi);
    [DllImport("kernel32.dll", SetLastError=true)] static extern IntPtr CreateJobObject(IntPtr attributes, IntPtr name);
    [DllImport("kernel32.dll", SetLastError=true)]
    static extern bool SetInformationJobObject(IntPtr job, int cls, ref Limits limits, int length);
    [DllImport("kernel32.dll", SetLastError=true)]
    static extern bool QueryInformationJobObject(IntPtr job, int cls, out Accounting info, int size, IntPtr length);
    [DllImport("kernel32.dll", EntryPoint="QueryInformationJobObject", SetLastError=true)]
    static extern bool QueryLimits(IntPtr job, int cls, out Limits info, int size, IntPtr length);
    [DllImport("kernel32.dll", EntryPoint="QueryInformationJobObject", SetLastError=true)]
    static extern bool QueryPids(IntPtr job, int cls, IntPtr buffer, int size, IntPtr length);
    [DllImport("kernel32.dll", SetLastError=true)] static extern bool AssignProcessToJobObject(IntPtr job, IntPtr process);
    [DllImport("kernel32.dll", SetLastError=true)] static extern bool TerminateJobObject(IntPtr job, uint result);
    [DllImport("kernel32.dll", SetLastError=true)] static extern bool TerminateProcess(IntPtr process, uint result);
    [DllImport("kernel32.dll")] static extern uint ResumeThread(IntPtr thread);
    [DllImport("kernel32.dll")] static extern uint WaitForSingleObject(IntPtr handle, uint milliseconds);
    [DllImport("kernel32.dll", SetLastError=true)] static extern bool GetExitCodeProcess(IntPtr process, out uint result);
    [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr handle);
    [DllImport("kernel32.dll", SetLastError=true)]
    static extern bool SetHandleInformation(IntPtr handle, uint mask, uint flags);
    [DllImport("kernel32.dll", SetLastError=true)]
    static extern bool IsProcessInJob(IntPtr process, IntPtr job, out bool result);

    static void Require(bool ok, string operation) {
        if (!ok) throw new Win32Exception(Marshal.GetLastWin32Error(), operation);
    }

    static Accounting GetAccounting(IntPtr job) {
        Accounting value;
        Require(QueryInformationJobObject(job, 1, out value, Marshal.SizeOf(typeof(Accounting)), IntPtr.Zero), "Query job");
        return value;
    }

    static int CountListedProcesses(IntPtr job, int rootPid) {
        const int capacity = 16;
        int size = 8 + IntPtr.Size * capacity;
        var buffer = Marshal.AllocHGlobal(size);
        try {
            Require(QueryPids(job, 3, buffer, size, IntPtr.Zero), "Query listed job processes");
            int count = Marshal.ReadInt32(buffer, 4);
            for (int i = 0; i < count; i++) {
                int pid = (int)Marshal.ReadIntPtr(buffer, 8 + i * IntPtr.Size).ToInt64();
                using (var process = Process.GetProcessById(pid))
                    Console.WriteLine("job_process=" + (pid == rootPid ? "root:" : "other:") + process.ProcessName);
            }
            return count;
        } finally {
            Marshal.FreeHGlobal(buffer);
        }
    }

    static uint Run(string exe, string flags, IntPtr sid, bool hangs, bool crashes = false, string capture = null,
                    bool cancel = false) {
        int attributeCount = capture == null ? 1 : 2;
        var size = IntPtr.Zero;
        InitializeProcThreadAttributeList(IntPtr.Zero, attributeCount, 0, ref size);
        Require(size != IntPtr.Zero, "Size startup attributes");
        var list = Marshal.AllocHGlobal(size);
        var capabilitySize = Marshal.SizeOf(typeof(Capabilities));
        var capabilities = Marshal.AllocHGlobal(capabilitySize);
        string root = Environment.GetEnvironmentVariable("SystemRoot");
        string local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        var environment = Marshal.StringToHGlobalUni("LOCALAPPDATA=" + local + "\0SYSTEMROOT=" + root + "\0WINDIR=" + root + "\0\0");
        var job = IntPtr.Zero;
        var child = new ProcessInfo();
        var captureHandles = IntPtr.Zero;
        FileStream stdout = null, stderr = null, stdin = null;
        bool initialized = false, assigned = false;
        try {
            Require(InitializeProcThreadAttributeList(list, attributeCount, 0, ref size), "Initialize startup attributes");
            initialized = true;
            Marshal.StructureToPtr(new Capabilities { Sid = sid }, capabilities, false);
            Require(UpdateProcThreadAttribute(list, 0, new IntPtr(0x20009), capabilities,
                new IntPtr(capabilitySize), IntPtr.Zero, IntPtr.Zero), "Apply security capabilities");
            job = CreateJobObject(IntPtr.Zero, IntPtr.Zero);
            Require(job != IntPtr.Zero, "Create job");
            var limits = new Limits { Flags = 0x2000 | 0x100 | 0x200 | 8, ProcessCount = 2,
                ProcessMemory = new UIntPtr(96 * 1024 * 1024), JobMemory = new UIntPtr(160 * 1024 * 1024) };
            Require(SetInformationJobObject(job, 9, ref limits, Marshal.SizeOf(typeof(Limits))), "Apply job limits");
            Limits effective;
            Require(QueryLimits(job, 9, out effective, Marshal.SizeOf(typeof(Limits)), IntPtr.Zero), "Query limits");
            if (effective.Flags != limits.Flags || effective.ProcessCount != limits.ProcessCount ||
                effective.ProcessMemory != limits.ProcessMemory || effective.JobMemory != limits.JobMemory)
                throw new InvalidOperationException("Effective job limits differ from requested limits");
            var startup = new Startup { Size = Marshal.SizeOf(typeof(Startup)), Attributes = list };
            if (capture != null) {
                stdin = File.Open(capture + ".in", FileMode.Create, FileAccess.ReadWrite, FileShare.ReadWrite);
                stdout = File.Open(capture + ".out", FileMode.CreateNew, FileAccess.Write, FileShare.Read);
                stderr = File.Open(capture + ".err", FileMode.CreateNew, FileAccess.Write, FileShare.Read);
                startup.Input = stdin.SafeFileHandle.DangerousGetHandle();
                startup.Output = stdout.SafeFileHandle.DangerousGetHandle();
                startup.Error = stderr.SafeFileHandle.DangerousGetHandle();
                startup.Flags = 0x100;
                captureHandles = Marshal.AllocHGlobal(3 * IntPtr.Size);
                IntPtr[] handles = { startup.Input, startup.Output, startup.Error };
                for (int i = 0; i < handles.Length; i++) {
                    Require(SetHandleInformation(handles[i], 1, 1), "Mark capture handle inheritable");
                    Marshal.WriteIntPtr(captureHandles, i * IntPtr.Size, handles[i]);
                }
                Require(UpdateProcThreadAttribute(list, 0, new IntPtr(0x20002), captureHandles,
                    new IntPtr(3 * IntPtr.Size), IntPtr.Zero, IntPtr.Zero), "Restrict inherited handles to standard streams");
            }
            Require(CreateProcess(exe, new StringBuilder("\"" + exe + "\" " + flags), IntPtr.Zero, IntPtr.Zero,
                capture != null, 0x00080000 | 0x00000400 | 0x08000000 | 4, environment, Path.GetDirectoryName(exe), ref startup, out child),
                "Create suspended AppContainer process");
            Require(AssignProcessToJobObject(job, child.Process), "Assign suspended process to job");
            assigned = true;
            Require(ResumeThread(child.Thread) != uint.MaxValue, "Resume process");
            uint wait = WaitForSingleObject(child.Process, cancel ? 1000u : hangs ? 4000u : 10000u);
            if (cancel) {
                uint active = GetAccounting(job).Active;
                if (wait != 258 || active < 1 || active > 2)
                    throw new InvalidOperationException("Unexpected Python cancellation state: wait=" + wait + ", active=" + active);
                Require(TerminateJobObject(job, 87), "Cancel Python job");
                Require(WaitForSingleObject(child.Process, 3000) == 0, "Wait for cancelled Python");
                if (GetAccounting(job).Active != 0)
                    throw new InvalidOperationException("Python job remained active after cancellation");
            }
            if (hangs) {
                var accounting = GetAccounting(job);
                int listed = CountListedProcesses(job, child.Pid);
                Require(TerminateJobObject(job, 88), "Terminate timed-out job");
                var stop = Stopwatch.StartNew();
                while (GetAccounting(job).Active != 0 && stop.ElapsedMilliseconds < 3000) Thread.Sleep(10);
                if (GetAccounting(job).Active != 0) throw new InvalidOperationException("Job processes survived timeout");
                Console.WriteLine("tree_cleanup_active=0");
                Console.WriteLine("job_active_before_timeout=" + accounting.Active);
                Console.WriteLine("job_listed_before_timeout=" + listed);
                if (wait != 258 || accounting.Active < 2 || accounting.Active > limits.ProcessCount)
                    throw new InvalidOperationException("Process quota did not match the observed tree; wait="
                        + wait + ", active=" + accounting.Active + ", total=" + accounting.Total);
            } else if (!cancel && wait != 0) {
                throw new InvalidOperationException("Unexpected process wait result " + wait);
            }
            uint code;
            Require(GetExitCodeProcess(child.Process, out code), "Get process exit code");
            if (crashes) {
                if (code != 23 || CountListedProcesses(job, child.Pid) != 1)
                    throw new InvalidOperationException("Expected nonzero root exit with one descendant");
                Require(TerminateJobObject(job, 88), "Terminate descendants after root failure");
                var stop = Stopwatch.StartNew();
                while (GetAccounting(job).Active != 0 && stop.ElapsedMilliseconds < 3000) Thread.Sleep(10);
                if (GetAccounting(job).Active != 0) throw new InvalidOperationException("Descendant survived root failure");
                Console.WriteLine("root_failure_cleanup_active=0");
            }
            return code;
        } finally {
            if (child.Process != IntPtr.Zero && !assigned) TerminateProcess(child.Process, 89);
            if (job != IntPtr.Zero) CloseHandle(job);
            if (child.Process != IntPtr.Zero) {
                WaitForSingleObject(child.Process, 3000);
                CloseHandle(child.Process);
                CloseHandle(child.Thread);
            }
            if (initialized) DeleteProcThreadAttributeList(list);
            if (captureHandles != IntPtr.Zero) Marshal.FreeHGlobal(captureHandles);
            if (stdin != null) stdin.Dispose();
            if (stdout != null) stdout.Dispose();
            if (stderr != null) stderr.Dispose();
            Marshal.FreeHGlobal(list);
            Marshal.FreeHGlobal(capabilities);
            Marshal.FreeHGlobal(environment);
        }
    }

    static int Check(string inside, string outside, int port) {
        try {
            if (File.ReadAllText(inside) != "synthetic input") return 10;
            if (Environment.GetEnvironmentVariable("QDE_SYNTHETIC_SECRET") != null) return 11;
            try { File.ReadAllText(outside); return 12; } catch (UnauthorizedAccessException) {}
            try {
                using (var file = new FileStream(outside, FileMode.Open, FileAccess.Write)) { return 13; }
            } catch (UnauthorizedAccessException) {}
            try {
                using (var socket = new TcpClient()) {
                    var pending = socket.BeginConnect(IPAddress.Loopback, port, null, null);
                    using (var ready = pending.AsyncWaitHandle) {
                        if (ready.WaitOne(1200)) { socket.EndConnect(pending); return 14; }
                    }
                }
            } catch (SocketException ex) {
                if (ex.SocketErrorCode != SocketError.AccessDenied) return 15;
            }
            try {
                var buffers = new System.Collections.Generic.List<byte[]>();
                for (int i = 0; i < 32; ++i) buffers.Add(new byte[8 * 1024 * 1024]);
                GC.KeepAlive(buffers);
                return 16;
            } catch (OutOfMemoryException) {}
            return 0;
        } catch (Exception) { return 17; }
    }

    static int Main(string[] args) {
        if (args.Length > 0) {
            if (args[0] == "check") return Check(args[1], args[2], int.Parse(args[3]));
            if (args[0] == "grandchild") { Thread.Sleep(60000); return 0; }
            if (args[0] == "hang" || args[0] == "fail-root") {
                string own = typeof(IsolationProbe).Assembly.Location;
                var startup = new Startup { Size = Marshal.SizeOf(typeof(Startup)) - IntPtr.Size };
                ProcessInfo one, two;
                if (!CreateProcess(own, new StringBuilder("\"" + own + "\" grandchild"), IntPtr.Zero, IntPtr.Zero,
                        false, 0x08000000, IntPtr.Zero, null, ref startup, out one)) return 20;
                CloseHandle(one.Thread);
                bool contained;
                if (!IsProcessInJob(one.Process, IntPtr.Zero, out contained) || !contained) return 21;
                CloseHandle(one.Process);
                if (args[0] == "fail-root") return 23;
                if (CreateProcess(own, new StringBuilder("\"" + own + "\" grandchild"), IntPtr.Zero, IntPtr.Zero,
                        false, 0x08000000, IntPtr.Zero, null, ref startup, out two)) {
                    TerminateProcess(two.Process, 89);
                    CloseHandle(two.Thread);
                    CloseHandle(two.Process);
                    return 18;
                }
                int error = Marshal.GetLastWin32Error();
                if (error != 5 && error != 1816) return 19;
                Thread.Sleep(60000);
                return 0;
            }
            return 99;
        }
        string name = "QdeSynthetic." + Guid.NewGuid().ToString("N");
        string root = Path.Combine(Path.GetTempPath(), name);
        IntPtr sid = IntPtr.Zero;
        Directory.CreateDirectory(root);
        var listener = new TcpListener(IPAddress.Loopback, 0);
        try {
            string copy = Path.Combine(root, "copy");
            string protectedFile = Path.Combine(root, "outside.txt");
            string inside = Path.Combine(copy, "inside.txt");
            string exe = Path.Combine(copy, "probe.exe");
            var folder = Directory.CreateDirectory(copy);
            File.WriteAllText(protectedFile, "fictional secret");
            File.WriteAllText(inside, "synthetic input");
            File.Copy(typeof(IsolationProbe).Assembly.Location, exe);
            string pythonFixture = Environment.GetEnvironmentVariable("QDE_FIXED_PROBE_RUNTIME");
            if (!String.IsNullOrEmpty(pythonFixture)) {
                foreach (string file in Directory.GetFiles(pythonFixture))
                    File.Copy(file, Path.Combine(copy, Path.GetFileName(file)));
            }
            Marshal.ThrowExceptionForHR(CreateAppContainerProfile(name, name, "Temporary QDE synthetic probe", IntPtr.Zero, 0, out sid));
            var acl = folder.GetAccessControl();
            acl.AddAccessRule(new FileSystemAccessRule(new SecurityIdentifier(sid), FileSystemRights.ReadAndExecute,
                InheritanceFlags.ContainerInherit | InheritanceFlags.ObjectInherit, PropagationFlags.None, AccessControlType.Allow));
            folder.SetAccessControl(acl);
            listener.Start();
            Environment.SetEnvironmentVariable("QDE_SYNTHETIC_SECRET", "fake-only");
            uint access = Run(exe, "check \"" + inside + "\" \"" + protectedFile + "\" "
                + ((IPEndPoint)listener.LocalEndpoint).Port, sid, false);
            Console.WriteLine("file/environment/loopback/memory exit=" + access);
            if (access != 0 || listener.Pending()) return 1;
            uint timeout = Run(exe, "hang", sid, true);
            Console.WriteLine("child-limit/tree/timeout exit=" + timeout);
            uint failed = Run(exe, "fail-root", sid, false, true);
            if (!String.IsNullOrEmpty(pythonFixture)) {
                string capture = Path.Combine(root, "python");
                uint pythonExit = Run(Path.Combine(copy, "python.exe"), "-I -S -B \""
                    + Path.Combine(copy, "qde_probe.py") + "\" \"" + protectedFile + "\" "
                    + ((IPEndPoint)listener.LocalEndpoint).Port, sid, false, false, capture);
                Console.WriteLine("python_exit=" + pythonExit);
                string pythonOutput = File.ReadAllText(capture + ".out");
                string pythonErrors = File.ReadAllText(capture + ".err");
                Console.WriteLine(pythonOutput.TrimEnd());
                Console.WriteLine(pythonErrors.TrimEnd());
                if (pythonExit != 0 || !pythonOutput.Contains("qde-python-tests=5") || listener.Pending()) return 4;
                string cancelCapture = Path.Combine(root, "python-cancel");
                uint cancelled = Run(Path.Combine(copy, "python.exe"), "-I -S -B \""
                    + Path.Combine(copy, "qde_probe.py") + "\" wait-for-cancel", sid, false, false, cancelCapture, true);
                Console.WriteLine("python_cancel_exit=" + cancelled);
                if (cancelled != 87 || !File.ReadAllText(cancelCapture + ".out").Contains("qde-python-waiting")) return 5;
            }
            return timeout == 88 && failed == 23 && File.ReadAllText(protectedFile) == "fictional secret" ? 0 : 2;
        } catch (Exception ex) {
            var win32 = ex as Win32Exception;
            Console.Error.WriteLine(ex.GetType().Name + ": " + ex.Message + " ("
                + (win32 == null ? ex.HResult : win32.NativeErrorCode) + ")");
            return 3;
        } finally {
            listener.Stop();
            Environment.SetEnvironmentVariable("QDE_SYNTHETIC_SECRET", null);
            if (sid != IntPtr.Zero) {
                FreeSid(sid);
                Console.WriteLine("profile_cleanup_hresult=" + DeleteAppContainerProfile(name));
            }
            Directory.Delete(root, true);
            Console.WriteLine("fixture_cleanup=" + !Directory.Exists(root));
        }
    }
}
