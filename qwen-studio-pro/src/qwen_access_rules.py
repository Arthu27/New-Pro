"""Platform-independent project path and content rules.

Shared by the Windows file layer (qwen_workspace_access), the agent core and Project
Intelligence. No Win32 calls here, so the agent logic and its tests import on any OS.
The values are moved unchanged from qwen_workspace_access, which re-exports them.
"""

import re

SKIP_NAMES = {
    'system32', '$recycle.bin', 'node_modules', 'vendor', 'dist', 'build', 'out', 'target', 'coverage', '__pycache__',
    'venv', 'site-packages', 'bin', 'obj', 'windows', 'windowsapps', 'program files',
    'program files (x86)', 'programdata', 'appdata', 'system volume information',
    'bionictools', 'package-lock.json', 'pnpm-lock.yaml', 'yarn.lock', 'composer.lock',
    'poetry.lock', 'uv.lock', 'pipfile.lock', 'cargo.lock', 'gemfile.lock',
    'ssh', 'certs', 'certificates', 'vault', 'keyring', 'id_rsa', 'id_ed25519',
    'authorized_keys', 'known_hosts', 'kubeconfig', 'serviceaccount', 'auth.json',
    'local.settings.json', 'local.properties', 'wp-config.php',
}
SECRET_NAME = re.compile(
    r'(?:^|[_. -])(?:env|credentials?|secrets?|passwords?|passwd|tokens?|'
    r'(?:api|private|access|signing|session|cookie|encryption)[_. -]?keys?|'
    r'service[_. -]?accounts?)(?:$|[_. -])'
)
SECRET_CONTENT = re.compile(
    r'-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----|'
    r'\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|'
    r'(?:AKIA|ASIA)[A-Z0-9]{16}|xox[baprs]-[A-Za-z0-9-]{10,}|sk-[A-Za-z0-9_-]{20,}|'
    r'AIza[A-Za-z0-9_-]{30,}|eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,})|'
    r'\b(?:[\w-]*(?:password|passwd|secret|(?:access|refresh|auth|bearer|bot)[_-]?token|'
    r'(?:api|private|access|signing|secret|session|cookie|encryption)[_-]?key)|token)["\']?\s*[:=]\s*'
    r'(?:["\'][^"\'\r\n]{1,}["\']|[A-Za-z0-9_/+.-]{8,}(?=[ \t\r\n,;#]|$))|'
    r'[A-Za-z][A-Za-z0-9+.-]*://[^\s/:]+:[^\s/@]+@',
    re.IGNORECASE,
)
INVALID_NAME = re.compile(r'[<>:"/\\|?*~\x00-\x1f\x7f\ud800-\udfff]')
DEVICE_NAME = re.compile(r'^(?:con|prn|aux|nul|clock\$|conin\$|conout\$|com[0-9¹²³]|lpt[0-9¹²³])(?: *\.|$)', re.I)
MAX_DEPTH = 16
MAX_DIR_ITEMS = 2000
BINARY_CONTROL = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]')


class AccessError(ValueError):
    """A safe, user-facing filesystem error."""


def safe_name(name):
    folded = name.casefold()
    return bool(name and len(name) <= 200 and not name.startswith('.') and not name.endswith((' ', '.'))
                and not INVALID_NAME.search(name) and not DEVICE_NAME.match(name)
                and folded not in SKIP_NAMES and not SECRET_NAME.search(folded))


def parts_for(value, *, folder=False):
    if value == '' and folder:
        return ()
    if not isinstance(value, str) or len(value) > 1200:
        raise AccessError('Недопустимый путь в проекте.')
    parts = tuple(value.split('/'))
    if len(parts) > MAX_DEPTH or not all(map(safe_name, parts)):
        raise AccessError('Недопустимый путь в проекте.')
    return parts
