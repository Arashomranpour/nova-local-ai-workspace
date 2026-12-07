"""Runs untrusted Python inside a restricted interpreter. Invoked by sandbox.py as: python -I sandbox_runner.py <code_file> <workdir>.
Defence in depth via sys.addaudithook (+ POSIX rlimits). This is NOT a security boundary against a determined attacker."""
import os
import sys

code_file, workdir = sys.argv[1], os.path.realpath(sys.argv[2])
READ_OK = tuple(os.path.realpath(p) for p in {sys.prefix, sys.base_prefix, sys.exec_prefix, sys.base_exec_prefix, workdir})
if sys.platform != "win32":
    import resource
    for lim, val in ((resource.RLIMIT_CPU, 10), (resource.RLIMIT_AS, 768 * 1024 * 1024), (resource.RLIMIT_FSIZE, 5 * 1024 * 1024)):
        try: resource.setrlimit(lim, (val, val))
        except (ValueError, OSError): pass

DENY_PREFIX = ("socket.", "subprocess.", "ctypes.", "os.exec", "os.spawn", "os.posix_spawn", "os.fork", "os.system", "os.kill", "os.startfile",
               "os.chmod", "os.chown", "os.symlink", "os.link", "winreg.", "webbrowser.")
PATH_EVENTS = {"os.remove", "os.rename", "os.mkdir", "os.rmdir", "os.truncate", "shutil.rmtree", "shutil.move", "shutil.copyfile", "os.utime"}


def _inside(path, roots):
    try:
        p = os.path.realpath(os.fsdecode(path))
    except (TypeError, ValueError):
        return False
    return any(p == r or p.startswith(r + os.sep) for r in roots)


def hook(event, args):
    if event.startswith(DENY_PREFIX):
        raise PermissionError(f"sandbox: '{event}' is blocked")
    if event == "open":
        path, mode = args[0], args[1] or "r"
        if isinstance(path, int):
            return
        writing = any(c in str(mode) for c in "wax+")
        if not _inside(path, (workdir,) if writing else READ_OK):
            raise PermissionError(f"sandbox: {'write' if writing else 'read'} access outside the working directory is blocked")
    elif event in PATH_EVENTS:
        for a in args[:2]:
            if isinstance(a, (str, bytes, os.PathLike)) and not _inside(a, (workdir,)):
                raise PermissionError(f"sandbox: '{event}' outside the working directory is blocked")


with open(code_file, encoding="utf-8") as f:
    source = f.read()
os.chdir(workdir)
compiled = compile(source, "<sandbox>", "exec")
sys.addaudithook(hook)
exec(compiled, {"__name__": "__main__"})
