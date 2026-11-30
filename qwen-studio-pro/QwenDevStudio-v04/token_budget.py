"""Conservative, dependency-free budgets for a local 16K model.

The UTF-8 byte estimate is deliberately pessimistic for Qwen text, not an exact
model tokenizer. The server's actual usage, when available, is kept separately.
No external requests or model configuration changes are made here.
"""
from dataclasses import dataclass, asdict

CONTEXT = 16384
MAX_INPUT_BYTES = 11000
TEMPLATE_ALLOWANCE = 512
RESERVE = 1024
MIN_OUTPUT = 256
MAX_GENERATION_OUTPUT = 8192

@dataclass(frozen=True)
class Budget:
    context: int
    input_bytes: int
    estimated_input: int
    reserve: int
    requested: int
    output: int

    def as_dict(self):
        return asdict(self)


def calculate(system, prompt, requested):
    if type(requested) is not int or requested <= 0:
        raise ValueError('Output budget must be a positive integer.')
    size = len(system.encode('utf-8')) + len(prompt.encode('utf-8'))
    if size > MAX_INPUT_BYTES:
        raise ValueError('Input byte budget exceeded. Split task or use fewer/smaller files.')
    estimate = size + TEMPLATE_ALLOWANCE
    available = CONTEXT - estimate - RESERVE
    if available < MIN_OUTPUT:
        raise ValueError('Insufficient context for a complete response. Split the task.')
    return Budget(CONTEXT, size, estimate, RESERVE, requested,
                  min(requested, MAX_GENERATION_OUTPUT, available))


def desired_output(stage, task='', current='', retry=False):
    if stage == 'file':
        size = len(task.encode('utf-8')) + len(current.encode('utf-8'))
        base = 4096 if size < 1500 else 6144
        return MAX_GENERATION_OUTPUT if retry else base
    if stage == 'patch':
        return 6144 if retry else 4096
    if stage == 'chunk':
        return 6144 if retry else 4096
    if stage in ('plan', 'review'):
        return 3072 if retry else 1536
    if stage == 'research':
        return 1024 if retry else 512
    return 4096 if retry else 2048


def context_rejected(message):
    text=str(message).lower()
    return any(x in text for x in ('context length','context window','context size','context budget','context_length'))


def recoverable_limit(message):
    message = str(message).lower()
    return ('incomplete model response: length' in message or
            'empty model content' in message or
            'empty or incomplete model content' in message or
            'generated file exceeds size limit' in message or
            context_rejected(message))


def usage_values(value):
    """Only trust explicit non-negative counts returned by the local API."""
    if not isinstance(value, dict):
        return None
    result = {k: value[k] for k in ('prompt_tokens','completion_tokens','total_tokens')
              if type(value.get(k)) is int and value[k] >= 0}
    return result or None
