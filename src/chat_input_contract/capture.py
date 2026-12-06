"""Explicit local fast-tokenizer capture. Does not load model weights or remote code."""
from __future__ import annotations

import base64
import copy
import ctypes
import hashlib
import importlib.metadata
import json
import os
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from .core import (
    MAX_CASES,
    MAX_CHARS,
    MAX_SEQUENCE,
    MAX_TOTAL_IDS,
    V2_PRODUCER,
    canonical_digest,
    exact_keys,
    require,
    text,
    validate_messages,
    validate_options,
    validate_snapshot,
)
from .errors import ContractError
from .io import decode_json, json_bytes, load_json, read_bytes

SPECIAL_KEYS = {'bos_token', 'eos_token', 'unk_token', 'pad_token', 'sep_token', 'cls_token', 'mask_token'}
CAPTURE_TIMEOUT_SECONDS = 60
CAPTURE_OUTPUT_BUDGET_BYTES = 64 * 1024 * 1024
CAPTURE_MEMORY_LIMIT_BYTES = 1024 * 1024 * 1024
CAPTURE_CHUNK_BYTES = 64 * 1024


def _close_stream(stream):
    try:
        stream.close()
    except OSError:
        pass


def _limit_worker_memory():
    """Apply an address-space ceiling in the child, where the OS supports it."""
    # `resource` only exists on POSIX. The caller reaches this path only under
    # os.name == 'posix', so the platform-specific attributes are real at runtime
    # even though a Windows type check cannot see them.
    import resource
    soft, hard = resource.getrlimit(resource.RLIMIT_AS)  # type: ignore[attr-defined, unused-ignore]
    limits = [CAPTURE_MEMORY_LIMIT_BYTES]
    limits.extend(limit for limit in (soft, hard) if limit != resource.RLIM_INFINITY)  # type: ignore[attr-defined, unused-ignore]
    resource.setrlimit(resource.RLIMIT_AS, (min(limits), hard))  # type: ignore[attr-defined, unused-ignore]


class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [('PerProcessUserTimeLimit', ctypes.c_longlong),
                ('PerJobUserTimeLimit', ctypes.c_longlong),
                ('LimitFlags', ctypes.c_uint32),
                ('MinimumWorkingSetSize', ctypes.c_size_t),
                ('MaximumWorkingSetSize', ctypes.c_size_t),
                ('ActiveProcessLimit', ctypes.c_uint32),
                ('Affinity', ctypes.c_size_t),
                ('PriorityClass', ctypes.c_uint32),
                ('SchedulingClass', ctypes.c_uint32)]


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [('ReadOperationCount', ctypes.c_ulonglong),
                ('WriteOperationCount', ctypes.c_ulonglong),
                ('OtherOperationCount', ctypes.c_ulonglong),
                ('ReadTransferCount', ctypes.c_ulonglong),
                ('WriteTransferCount', ctypes.c_ulonglong),
                ('OtherTransferCount', ctypes.c_ulonglong)]


class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [('BasicLimitInformation', _JOBOBJECT_BASIC_LIMIT_INFORMATION),
                ('IoInfo', _IO_COUNTERS),
                ('ProcessMemoryLimit', ctypes.c_size_t),
                ('JobMemoryLimit', ctypes.c_size_t),
                ('PeakProcessMemoryUsed', ctypes.c_size_t),
                ('PeakJobMemoryUsed', ctypes.c_size_t)]


class _JOBOBJECT_BASIC_ACCOUNTING_INFORMATION(ctypes.Structure):
    _fields_ = [('TotalUserTime', ctypes.c_longlong),
                ('TotalKernelTime', ctypes.c_longlong),
                ('ThisPeriodTotalUserTime', ctypes.c_longlong),
                ('ThisPeriodTotalKernelTime', ctypes.c_longlong),
                ('TotalPageFaultCount', ctypes.c_uint32),
                ('TotalProcesses', ctypes.c_uint32),
                ('ActiveProcesses', ctypes.c_uint32),
                ('TotalTerminatedProcesses', ctypes.c_uint32)]


def _windows_os_error(action):
    error = ctypes.get_last_error()  # type: ignore[attr-defined, unused-ignore]
    return OSError(error, f'{action}: {os.strerror(error)}')


class _WindowsWorkerProcess:
    """A suspended Windows worker assigned to a kill-on-close Job Object."""

    def __init__(self, command, env):
        import _winapi
        import msvcrt

        kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)  # type: ignore[attr-defined, unused-ignore]
        kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
        kernel32.CreateJobObjectW.restype = ctypes.c_void_p
        kernel32.SetInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int,
                                                     ctypes.c_void_p, ctypes.c_uint32]
        kernel32.SetInformationJobObject.restype = ctypes.c_int
        kernel32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        kernel32.AssignProcessToJobObject.restype = ctypes.c_int
        kernel32.ResumeThread.argtypes = [ctypes.c_void_p]
        kernel32.ResumeThread.restype = ctypes.c_uint32
        kernel32.TerminateJobObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        kernel32.TerminateJobObject.restype = ctypes.c_int
        kernel32.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        kernel32.TerminateProcess.restype = ctypes.c_int
        kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        kernel32.WaitForSingleObject.restype = ctypes.c_uint32
        kernel32.GetExitCodeProcess.argtypes = [ctypes.c_void_p,
                                                ctypes.POINTER(ctypes.c_uint32)]
        kernel32.GetExitCodeProcess.restype = ctypes.c_int
        kernel32.QueryInformationJobObject.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32,
            ctypes.c_void_p]
        kernel32.QueryInformationJobObject.restype = ctypes.c_int
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_int
        self._kernel32 = kernel32
        self._command = command
        self._job = kernel32.CreateJobObjectW(None, None)
        if not self._job:
            raise _windows_os_error('CreateJobObjectW')

        process = thread = None
        stdin_read = stdin_write = stdout_read = stdout_write = stderr_read = stderr_write = None
        owned_fds = []
        child_fds = []
        streams = []
        try:
            limits = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
            limits.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not kernel32.SetInformationJobObject(
                    self._job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
                raise _windows_os_error('SetInformationJobObject')

            stdin_read, stdin_write = os.pipe()
            stdout_read, stdout_write = os.pipe()
            stderr_read, stderr_write = os.pipe()
            owned_fds = [stdin_read, stdin_write, stdout_read, stdout_write,
                         stderr_read, stderr_write]
            child_fds = [stdin_read, stdout_write, stderr_write]
            for fd in child_fds:
                os.set_inheritable(fd, True)
            startup = subprocess.STARTUPINFO()  # type: ignore[attr-defined, unused-ignore]
            startup.dwFlags = subprocess.STARTF_USESTDHANDLES  # type: ignore[attr-defined, unused-ignore]
            startup.hStdInput = msvcrt.get_osfhandle(stdin_read)  # type: ignore[attr-defined, unused-ignore]
            startup.hStdOutput = msvcrt.get_osfhandle(stdout_write)  # type: ignore[attr-defined, unused-ignore]
            startup.hStdError = msvcrt.get_osfhandle(stderr_write)  # type: ignore[attr-defined, unused-ignore]
            startup.lpAttributeList = {
                'handle_list': [startup.hStdInput, startup.hStdOutput, startup.hStdError]}
            flags = (getattr(subprocess, 'CREATE_NO_WINDOW', 0) |
                     0x00000004 | 0x00080000)  # CREATE_SUSPENDED | EXTENDED_STARTUPINFO_PRESENT
            if env is not None:
                flags |= 0x00000400  # CREATE_UNICODE_ENVIRONMENT
            process, thread, self.pid, _ = _winapi.CreateProcess(  # type: ignore[attr-defined, unused-ignore]
                os.fsdecode(command[0]), subprocess.list2cmdline(command), None, None,
                True, flags, env, None, startup)
            if not kernel32.AssignProcessToJobObject(self._job, process):
                raise _windows_os_error('AssignProcessToJobObject')
            if kernel32.ResumeThread(thread) == 0xFFFFFFFF:
                raise _windows_os_error('ResumeThread')
            kernel32.CloseHandle(thread)
            thread = None

            for fd in child_fds:
                os.close(fd)
                owned_fds.remove(fd)
            self.stdin = os.fdopen(stdin_write, 'wb', buffering=0)
            owned_fds.remove(stdin_write)
            streams.append(self.stdin)
            self.stdout = os.fdopen(stdout_read, 'rb', buffering=0)
            owned_fds.remove(stdout_read)
            streams.append(self.stdout)
            self.stderr = os.fdopen(stderr_read, 'rb', buffering=0)
            owned_fds.remove(stderr_read)
            streams.append(self.stderr)
            self._process = process
            self.returncode = None
            self._closed = False
        except BaseException:
            if process and kernel32.TerminateProcess(process, 1):
                kernel32.WaitForSingleObject(process, 0xFFFFFFFF)
            if thread:
                kernel32.CloseHandle(thread)
            if process:
                kernel32.CloseHandle(process)
            kernel32.CloseHandle(self._job)
            for stream in streams:
                _close_stream(stream)
            for fd in owned_fds:
                try:
                    os.close(fd)
                except OSError:
                    pass
            raise

    def _exit_code(self):
        code = ctypes.c_uint32()
        if not self._kernel32.GetExitCodeProcess(self._process, ctypes.byref(code)):
            raise _windows_os_error('GetExitCodeProcess')
        return code.value

    def poll(self):
        if self.returncode is not None:
            return self.returncode
        result = self._kernel32.WaitForSingleObject(self._process, 0)
        if result == 258:  # WAIT_TIMEOUT
            return None
        if result != 0:
            raise _windows_os_error('WaitForSingleObject')
        self.returncode = self._exit_code()
        return self.returncode

    def wait(self, timeout=None):
        if self.returncode is not None:
            return self.returncode
        milliseconds = 0xFFFFFFFF if timeout is None else max(0, int(timeout * 1000))
        result = self._kernel32.WaitForSingleObject(self._process, milliseconds)
        if result == 258:
            raise subprocess.TimeoutExpired(self._command, timeout)
        if result != 0:
            raise _windows_os_error('WaitForSingleObject')
        self.returncode = self._exit_code()
        return self.returncode

    def _active_processes(self):
        information = _JOBOBJECT_BASIC_ACCOUNTING_INFORMATION()
        if not self._kernel32.QueryInformationJobObject(
                self._job, 1, ctypes.byref(information), ctypes.sizeof(information), None):
            raise _windows_os_error('QueryInformationJobObject')
        return information.ActiveProcesses

    def kill(self):
        if self.poll() is not None:
            return
        if not self._kernel32.TerminateJobObject(self._job, 1):
            if self.poll() is None:
                raise _windows_os_error('TerminateJobObject')

    def close(self):
        if self._closed:
            return
        self._closed = True
        try:
            try:
                self._kernel32.TerminateJobObject(self._job, 1)
            except OSError:
                pass
            deadline = time.monotonic() + 1
            while time.monotonic() < deadline:
                try:
                    if self._active_processes() == 0:
                        break
                except OSError:
                    break
                time.sleep(0.01)
        finally:
            self._kernel32.CloseHandle(self._job)
            self._kernel32.CloseHandle(self._process)


def _run_worker(worker, payload, *, env=None):
    """Stream a worker's pipes under one byte budget, always killing/reaping it.

    Only bounded stdout is retained. Stderr is drained and counted, never stored
    or exported. Threads keep both pipes moving while stdin is written, so a
    noisy worker cannot deadlock or bypass the budget through the other pipe.
    """
    command = [sys.executable, str(worker)] if isinstance(worker, (str, os.PathLike)) else list(worker)
    stdout = bytearray()
    lock = threading.Lock()
    exceeded = threading.Event()
    read_errors = []
    total = 0
    process: subprocess.Popen | _WindowsWorkerProcess | None = None
    threads = []
    need_group_cleanup = False
    deadline = time.monotonic() + CAPTURE_TIMEOUT_SECONDS

    def read_pipe(stream, keep):
        nonlocal total
        try:
            while not exceeded.is_set():
                chunk = stream.read(CAPTURE_CHUNK_BYTES)
                if not chunk:
                    break
                with lock:
                    if total + len(chunk) > CAPTURE_OUTPUT_BUDGET_BYTES:
                        exceeded.set()
                        break
                    total += len(chunk)
                    if keep:
                        stdout.extend(chunk)
        except OSError:
            read_errors.append(True)

    def write_input(stream):
        view = memoryview(payload)
        try:
            while view and not exceeded.is_set():
                written = stream.write(view)
                if not written:
                    break
                view = view[written:]
        except OSError:
            # A worker may reject input or exit early; its status decides failure.
            pass
        finally:
            try:
                stream.close()
            except OSError:
                pass

    kwargs = dict(stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                  bufsize=0, env=env, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if os.name == 'posix':
        kwargs['preexec_fn'] = _limit_worker_memory
        kwargs['start_new_session'] = True
    try:
        if os.name == 'nt':
            process = _WindowsWorkerProcess(command, env)
        else:
            process = subprocess.Popen(command, **kwargs)
        threads = [threading.Thread(target=read_pipe, args=(process.stdout, True), daemon=True),
                   threading.Thread(target=read_pipe, args=(process.stderr, False), daemon=True),
                   threading.Thread(target=write_input, args=(process.stdin,), daemon=True)]
        for thread in threads:
            thread.start()
        while process.poll() is None:
            if exceeded.is_set():
                need_group_cleanup = True
                raise ContractError('CAPTURE_OUTPUT_BUDGET',
                                    'Local capture worker exceeded its output budget; raw output is not exported.')
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                need_group_cleanup = True
                raise ContractError('CAPTURE_TIMEOUT', 'Capture exceeded its wall-clock limit.')
            exceeded.wait(min(0.01, remaining))
        try:
            returncode = process.wait(timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            need_group_cleanup = True
            raise ContractError('CAPTURE_TIMEOUT', 'Capture exceeded its wall-clock limit.') from None
        if exceeded.is_set():
            need_group_cleanup = True
            raise ContractError('CAPTURE_OUTPUT_BUDGET',
                                'Local capture worker exceeded its output budget; raw output is not exported.')
        for thread in threads:
            thread.join(timeout=max(0, deadline - time.monotonic()))
        if any(thread.is_alive() for thread in threads):
            need_group_cleanup = True
            raise ContractError('CAPTURE_TIMEOUT',
                                'Capture pipes remained open after the worker exited; inherited handles were not closed before the deadline.')
        if read_errors:
            raise ContractError('CAPTURE_FAILED', 'Could not read the local capture worker output.')
        if returncode != 0:
            raise ContractError('CAPTURE_FAILED', 'Local capture worker failed; raw stderr is not exported.')
        return bytes(stdout)
    except ContractError:
        raise
    except OSError:
        raise ContractError('CAPTURE_FAILED', 'Could not start or clean up the local capture worker.') from None
    finally:
        if process is not None:
            try:
                if need_group_cleanup and os.name == 'posix':
                    try:
                        os.killpg(process.pid, signal.SIGKILL)  # type: ignore[attr-defined, unused-ignore]
                    except OSError:
                        pass
                if process.poll() is None:
                    try:
                        process.kill()
                    except OSError:
                        pass
                process.wait()
            finally:
                if isinstance(process, _WindowsWorkerProcess):
                    process.close()
            for stream in (process.stdin, process.stdout, process.stderr):
                if stream is not None:
                    threading.Thread(target=_close_stream, args=(stream,), daemon=True).start()
        cleanup_deadline = time.monotonic() + 1
        for thread in threads:
            thread.join(timeout=max(0, cleanup_deadline - time.monotonic()))


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def manifest_inputs(path):
    """Validate before importing Transformers; return manifest and exact local inputs."""
    manifest_path = Path(path).resolve()
    manifest = load_json(manifest_path, max_bytes=2 * 1024 * 1024)
    code = 'INVALID_MANIFEST'
    exact_keys(manifest, {'schema_version', 'tokenizer', 'template', 'special_tokens', 'options', 'cases'}, code)
    require(type(manifest['schema_version']) is int and manifest['schema_version'] in (1, 2),
            'Unknown manifest version.', code)
    for key in ('tokenizer', 'template'):
        name = manifest[key]
        require(text(name, nonempty=True) and '://' not in name and '\x00' not in name,
                'Expected a local input path, not a URL.', code)
    specials = manifest['special_tokens']
    require(type(specials) is dict and set(specials) <= SPECIAL_KEYS, 'Unknown special-token setting.', code)
    require(all(text(v) and len(v) <= 4096 for v in specials.values()),
            'Special tokens must be strings.', code)
    validate_options(manifest['options'], code)
    cases = manifest['cases']
    require(type(cases) is list and bool(cases), 'At least one input case is required.', code)
    require(len(cases) <= MAX_CASES, 'Case budget exceeded.', 'BUDGET_EXCEEDED')
    seen, chars = set(), 0
    for case in cases:
        exact_keys(case, {'id', 'messages'}, code)
        ident = case['id']
        require(text(ident, nonempty=True) and len(ident) <= 128, 'Invalid case identifier.', code)
        require(ident not in seen, 'Duplicate case identifier.', code)
        seen.add(ident)
        chars += validate_messages(case['messages'], code, rich=manifest['schema_version'] == 2)
        require(chars <= MAX_CHARS, 'Message character budget exceeded.', 'BUDGET_EXCEEDED')
    tokenizer = (manifest_path.parent / manifest['tokenizer']).resolve()
    template = (manifest_path.parent / manifest['template']).resolve()
    return manifest, (manifest_path, tokenizer, template)


@dataclass(frozen=True)
class PreparedCapture:
    payload: bytes
    protected: tuple[Path, ...]


def prepare_capture(path: str | Path) -> PreparedCapture:
    manifest, protected = manifest_inputs(path)
    _, tokenizer_path, template_path = protected
    raw = read_bytes(tokenizer_path, 64 * 1024 * 1024)
    decode_json(raw)
    template_raw = read_bytes(template_path, 128 * 1024)
    payload = json.dumps({'manifest': manifest,
                          'tokenizer': base64.b64encode(raw).decode('ascii'),
                          'template': base64.b64encode(template_raw).decode('ascii')},
                         ensure_ascii=True, allow_nan=False).encode('utf-8')
    require(len(payload) <= 128 * 1024 * 1024, 'Capture transport budget exceeded.', 'BUDGET_EXCEEDED')
    return PreparedCapture(payload, protected)


def capture_prepared(prepared: PreparedCapture) -> dict:
    """Run native dependencies behind a bounded subprocess output boundary.

    This limits run duration, combined pipe output and (on POSIX) address space,
    not OS privileges. It is not a hostile-code or hard RAM/CPU sandbox.
    """
    env = dict(os.environ, HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1',
               PYTHONPATH=str(Path(__file__).resolve().parents[1]), PYTHONIOENCODING='utf-8')
    stdout = _run_worker([sys.executable, '-m', 'chat_input_contract._worker'], prepared.payload, env=env)
    result = decode_json(stdout)
    if type(result) is dict and set(result) == {'error'}:
        messages = {
            'CAPTURE_DEPENDENCY': 'Install the tested capture extra.',
            'CAPTURE_INCONSISTENT': 'Observed direct and rendered routes disagree; use a stable template.',
            'BUDGET_EXCEEDED': 'Capture exceeded its declared size budget.',
        }
        code = result['error'] if result['error'] in messages else 'CAPTURE_FAILED'
        raise ContractError(code, messages.get(code, 'Local tokenizer or template execution failed.'))
    validate_snapshot(result)
    return result


def capture_manifest(path: str | Path) -> dict:
    return capture_prepared(prepare_capture(path))


def execute_capture(manifest: dict, raw: bytes, template_raw: bytes) -> dict:
    """Internal worker implementation; callers should use capture_manifest."""
    try:
        template = template_raw.decode('utf-8')
    except UnicodeError:
        raise ContractError('INVALID_MANIFEST', 'Template must be UTF-8 text.') from None
    try:
        from tokenizers import Tokenizer
        from transformers import PreTrainedTokenizerFast
    except ImportError:
        raise ContractError('CAPTURE_DEPENDENCY', 'Install the capture extra with the tested dependencies.') from None
    try:
        # Parse the same bytes we fingerprint; do not reopen a potentially changed file.
        backend = Tokenizer.from_str(raw.decode('utf-8'))
        tokenizer = PreTrainedTokenizerFast(tokenizer_object=backend, chat_template=template,
                                           **manifest['special_tokens'])
        result = {
            'schema_version': manifest['schema_version'],
            # The producer identifies the schema generation, not the release version:
            # schema v2 is pinned to V2_PRODUCER for compatibility.
            'producer': V2_PRODUCER,
            'runtime': {name: importlib.metadata.version(name) for name in ('transformers', 'tokenizers', 'jinja2')},
            'artifacts': {
                'tokenizer_sha256': digest(raw), 'template_sha256': digest(template_raw),
                'vocabulary_sha256': canonical_digest({'vocab': tokenizer.get_vocab(),
                                                       'special_tokens': tokenizer.special_tokens_map})},
            'options': dict(manifest['options']), 'cases': []}
        options = manifest['options']
        flags = {k: options[k] for k in ('add_generation_prompt', 'continue_final_message')}
        total = 0
        for case in manifest['cases']:
            messages = case['messages']
            recorded_messages = copy.deepcopy(messages)
            messages_sha256 = canonical_digest(recorded_messages)
            rendered = tokenizer.apply_chat_template(messages, tokenize=False, **flags)
            require(type(rendered) is str, 'Expected a text rendering.', 'CAPTURE_FAILED')
            require(len(rendered) <= MAX_CHARS, 'Render budget exceeded.', 'BUDGET_EXCEEDED')
            direct = tokenizer.apply_chat_template(messages, tokenize=True, return_dict=False,
                                                   padding=False, truncation=False, **flags)
            unprocessed = tokenizer.encode(rendered, add_special_tokens=False, padding=False, truncation=False)
            postprocessed = tokenizer.encode(rendered, add_special_tokens=True, padding=False, truncation=False)
            for seq in (direct, unprocessed, postprocessed):
                require(type(seq) is list and len(seq) <= MAX_SEQUENCE,
                        'Token sequence budget exceeded.', 'BUDGET_EXCEEDED')
            require(direct == unprocessed,
                    'Observed rendering and direct route disagree.', 'CAPTURE_INCONSISTENT')
            selected = direct if options['route'] == 'direct' else (
                postprocessed if options['add_special_tokens'] else unprocessed)
            total += len(selected)
            require(total <= MAX_TOTAL_IDS, 'Total token budget exceeded.', 'BUDGET_EXCEEDED')
            captured = {'id': case['id'], 'messages_sha256': messages_sha256,
                        'rendered_text': rendered, 'input_ids': selected,
                        'tokens': tokenizer.convert_ids_to_tokens(selected),
                        'direct_ids': direct, 'unprocessed_ids': unprocessed,
                        'postprocessed_ids': postprocessed}
            if manifest['schema_version'] == 2:
                captured['messages'] = recorded_messages
            result['cases'].append(captured)
        validate_snapshot(result)
        # A successful capture must be serializable within its own reader's limit.
        json_bytes(result)
        return result
    except ContractError:
        raise
    except Exception:
        # Template exceptions can contain entire prompts. Do not echo library exception text.
        raise ContractError('CAPTURE_FAILED', 'Local tokenizer or template execution failed; check supported inputs.') from None
