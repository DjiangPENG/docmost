import os
import resource
import subprocess
from dataclasses import dataclass


class SandboxUnavailable(Exception):
    pass


@dataclass
class SandboxResult:
    ok: bool
    stdout: str = ""
    stderr: str = ""
    returncode: int | None = None
    error: str | None = None


class CodeSandbox:
    """Run short Python snippets with CPU/memory limits and network isolation probe."""

    def __init__(
        self,
        cpu_seconds: int = 3,
        memory_mb: int = 256,
        timeout_grace: float = 1.0,
        network_probe=None,
        command_prefix: list[str] | None = None,
        drop_to_uid: int | None = 65534,
    ):
        self.cpu_seconds = cpu_seconds
        self.memory_mb = memory_mb
        self.timeout_grace = timeout_grace
        self._network_probe = network_probe
        self._command_prefix = command_prefix
        self.drop_to_uid = drop_to_uid

    def network_isolation_available(self) -> bool:
        if self._network_probe is not None:
            return bool(self._network_probe())
        try:
            result = subprocess.run(
                ["unshare", "-n", "true"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=2,
            )
            return result.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    def _preexec(self):
        memory_bytes = self.memory_mb * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_CPU, (self.cpu_seconds, self.cpu_seconds))
        resource.setrlimit(resource.RLIMIT_AS, (memory_bytes, memory_bytes))
        if os.geteuid() == 0 and self.drop_to_uid is not None:
            os.setgid(self.drop_to_uid)
            os.setuid(self.drop_to_uid)

    def run(self, code: str) -> SandboxResult:
        if not self.network_isolation_available():
            raise SandboxUnavailable(
                "Code sandbox network isolation probe failed; refusing to run code"
            )
        prefix = self._command_prefix
        if prefix is None:
            prefix = ["unshare", "-n", "--"]
        command = [*prefix, "python3", "-I", "-c", code]
        try:
            proc = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=self.cpu_seconds + self.timeout_grace,
                preexec_fn=self._preexec,
                env={"PATH": os.environ.get("PATH", "/usr/bin:/bin")},
            )
            return SandboxResult(
                ok=proc.returncode == 0,
                stdout=proc.stdout,
                stderr=proc.stderr,
                returncode=proc.returncode,
            )
        except subprocess.TimeoutExpired as exc:
            stdout = exc.stdout.decode() if isinstance(exc.stdout, bytes) else (exc.stdout or "")
            stderr = exc.stderr.decode() if isinstance(exc.stderr, bytes) else (exc.stderr or "")
            return SandboxResult(
                ok=False,
                stdout=stdout,
                stderr=stderr,
                error="execution timed out",
            )
        except OSError as exc:
            raise SandboxUnavailable(str(exc)) from exc
