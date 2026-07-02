"""Ingest POSIX/BSD libc function signatures from the live macOS SDK headers.

BridgeSupport (`ingest_bridgesupport.py`) has no coverage here — it's a
Cocoa-bridging metadata format, never meant for plain libc — so `malloc`,
`open`, `read`, etc. are invisible to `bs_functions`. This fills that gap the
same faithful, deterministic way `ingest_runtime.py` walks the Obj-C runtime:
ask an authoritative tool for the ground truth rather than hand-typing
signatures from memory.

Approach: compile one translation unit `#include`-ing a curated set of
POSIX/BSD headers, dump the AST as JSON (`clang -Xclang -ast-dump=json
-fsyntax-only`), and pull out every `FunctionDecl` whose name is in
`POSIX_FUNCTIONS`. `POSIX_FUNCTIONS` only decides *which* names we look for
and which header we file them under for documentation — the signature itself
(return type, each arg's type, variadic-ness) comes straight from clang's
canonical `qualType` strings, not from this list.

Coverage is a curated, not exhaustive, slice: the POSIX.1/SUSv4 + common
BSD/Darwin systems-programming surface (process control, file I/O, memory,
threads, sockets, time, signals, dirent, dlfcn, string/mem, stdio) — the part
an assembler's `invoke` realistically wants offline help for, not all ~30k
libc symbols.

A handful of POSIX.1 names in `NAME_TO_HEADER` may legitimately not resolve —
that's a fact about this platform, not an ingest bug: `fdatasync` is not a
Darwin libc function (only a `sys/syscall.h` syscall number — Linux-only as
an exported symbol; deliberately not in this list), and `htons`/`htonl`/
`ntohs`/`ntohl` are declared as real functions in `sys/_endian.h` but
immediately macro-shadowed (`#define htons(x) __DARWIN_OSSwapInt16(x)`), so
they never appear as a callable symbol on this SDK.
"""

import json
import subprocess

# name -> header, for documentation/provenance only (see module docstring).
POSIX_FUNCTIONS: dict[str, list[str]] = {
    "unistd.h": [
        "read", "write", "close", "lseek", "pipe", "dup", "dup2",
        "fork", "vfork", "execve", "execv", "execvp", "execl", "execlp", "execle",
        "_exit", "getpid", "getppid", "getuid", "geteuid", "getgid", "getegid",
        "setuid", "seteuid", "setgid", "setegid", "chdir", "fchdir", "getcwd",
        "chown", "fchown", "lchown", "chmod", "fchmod", "unlink", "rmdir",
        "access", "alarm", "sleep", "usleep", "pause", "isatty", "ttyname",
        "gethostname", "sethostname", "symlink", "readlink", "link", "sync",
        "fsync", "ftruncate", "truncate", "pathconf", "sysconf",
        "getpgrp", "setpgid", "getsid", "setsid", "tcgetpgrp", "tcsetpgrp",
    ],
    "fcntl.h": ["open", "openat", "creat", "fcntl"],
    "sys/stat.h": ["stat", "fstat", "lstat", "fstatat", "mkdir", "mkdirat", "mknod", "umask", "chmod"],
    "stdio.h": [
        "fopen", "fdopen", "freopen", "fclose", "fread", "fwrite", "fseek",
        "ftell", "rewind", "fgetc", "fputc", "fgets", "fputs", "printf",
        "fprintf", "sprintf", "snprintf", "vprintf", "vfprintf", "vsnprintf",
        "scanf", "fscanf", "sscanf", "perror", "fflush", "feof", "ferror",
        "clearerr", "remove", "rename", "tmpfile", "tmpnam", "popen", "pclose",
        "fileno", "getline", "getdelim", "setvbuf", "setbuf", "ungetc", "puts",
    ],
    "stdlib.h": [
        "malloc", "calloc", "realloc", "free", "exit", "atexit", "abort",
        "atoi", "atol", "atoll", "strtol", "strtoul", "strtoll", "strtoull",
        "strtod", "getenv", "setenv", "unsetenv", "putenv", "system",
        "realpath", "mkstemp", "mktemp", "qsort", "bsearch", "rand", "srand",
        "random", "srandom", "abs", "labs", "llabs", "div", "ldiv",
    ],
    "string.h": [
        "strlen", "strcpy", "strncpy", "strcat", "strncat", "strcmp",
        "strncmp", "strcasecmp", "strncasecmp", "strchr", "strrchr", "strstr",
        "strtok", "strtok_r", "strdup", "strndup", "memcpy", "memmove",
        "memset", "memcmp", "memchr", "strerror", "strerror_r", "strspn",
        "strcspn", "strpbrk",
    ],
    "sys/socket.h": [
        "socket", "bind", "listen", "accept", "connect", "send", "recv",
        "sendto", "recvfrom", "sendmsg", "recvmsg", "shutdown", "getsockname",
        "getpeername", "setsockopt", "getsockopt", "socketpair",
    ],
    "arpa/inet.h": ["inet_pton", "inet_ntop", "htons", "htonl", "ntohs", "ntohl"],
    "netdb.h": ["getaddrinfo", "freeaddrinfo", "gai_strerror", "getnameinfo"],
    "sys/mman.h": ["mmap", "munmap", "mprotect", "msync", "madvise", "mlock", "munlock"],
    "sys/wait.h": ["wait", "waitpid", "wait3", "wait4"],
    "pthread.h": [
        "pthread_create", "pthread_join", "pthread_detach", "pthread_exit",
        "pthread_self", "pthread_equal", "pthread_cancel",
        "pthread_mutex_init", "pthread_mutex_destroy", "pthread_mutex_lock",
        "pthread_mutex_unlock", "pthread_mutex_trylock",
        "pthread_cond_init", "pthread_cond_destroy", "pthread_cond_wait",
        "pthread_cond_signal", "pthread_cond_broadcast", "pthread_cond_timedwait",
        "pthread_attr_init", "pthread_attr_destroy",
        "pthread_rwlock_init", "pthread_rwlock_rdlock", "pthread_rwlock_wrlock",
        "pthread_rwlock_unlock", "pthread_key_create", "pthread_setspecific",
        "pthread_getspecific", "pthread_once",
    ],
    "signal.h": [
        "signal", "kill", "raise", "sigaction", "sigemptyset", "sigfillset",
        "sigaddset", "sigdelset", "sigismember", "sigprocmask", "sigpending",
        "sigsuspend", "sigwait", "sigaltstack",
    ],
    "time.h": [
        "time", "clock_gettime", "clock_getres", "nanosleep",
        "localtime", "gmtime", "mktime", "strftime", "strptime", "difftime",
        "clock", "asctime", "ctime",
    ],
    # Darwin declares gettimeofday/struct timeval in sys/time.h, not time.h.
    "sys/time.h": ["gettimeofday"],
    "dirent.h": ["opendir", "readdir", "closedir", "rewinddir", "telldir", "seekdir", "scandir"],
    "dlfcn.h": ["dlopen", "dlsym", "dlclose", "dlerror"],
    "poll.h": ["poll"],
    "sys/select.h": ["select", "pselect"],
    "sched.h": ["sched_yield", "sched_get_priority_max", "sched_get_priority_min"],
    "semaphore.h": [
        "sem_init", "sem_destroy", "sem_wait", "sem_trywait", "sem_post",
        "sem_getvalue", "sem_open", "sem_close", "sem_unlink",
    ],
    "ctype.h": [
        "isalpha", "isdigit", "isalnum", "isspace", "isupper", "islower",
        "toupper", "tolower", "isxdigit", "ispunct",
    ],
}

NAME_TO_HEADER = {name: header for header, names in POSIX_FUNCTIONS.items() for name in names}


def _split_return_and_params(qual_type: str) -> str:
    """Return the substring of `qual_type` before the outer parameter list's
    opening paren — i.e. the return type, for display. Correct whenever there
    is exactly one depth-0 paren group (`RetType (Args)`, true for the
    overwhelming majority of C declarations).

    A function that itself RETURNS a function pointer (POSIX has exactly one
    in this curated set: `signal`, `void (*(int, void (*)(int)))(int)`) is
    genuinely ambiguous to resolve this way — C's declarator grammar nests the
    real parameter list *inside* the return type's own declarator, not at
    depth 0, so bracket-counting alone can't recover it (that needs a real C
    declarator parser, which this ingest deliberately doesn't carry). Rather
    than emit a plausible-looking but WRONG string, detect the ambiguity (more
    than one depth-0 paren group) and say so — the raw `qualtype` column
    always has the real signature.
    """
    depth = 0
    depth0_groups = 0
    for c in qual_type:
        if c == "(":
            if depth == 0:
                depth0_groups += 1
            depth += 1
        elif c == ")":
            depth -= 1
    if depth0_groups != 1:
        return "<complex declarator, see qualtype>"
    idx = qual_type.index("(")
    return qual_type[:idx].strip()


def _sdk_path() -> str:
    return subprocess.run(
        ["xcrun", "--show-sdk-path"], capture_output=True, text=True, check=True
    ).stdout.strip()


def _dump_ast() -> dict:
    includes = "\n".join(f"#include <{h}>" for h in POSIX_FUNCTIONS)
    src = includes + "\n"
    # A non-Apple clang (e.g. Homebrew's) doesn't auto-discover the SDK the way
    # Apple's /usr/bin/clang wrapper does when reading from stdin — pass it
    # explicitly so this works regardless of which clang is first on PATH.
    proc = subprocess.run(
        ["clang", "-Xclang", "-ast-dump=json", "-fsyntax-only", "-x", "c",
         "--target=arm64-apple-macos11", "-isysroot", _sdk_path(), "-"],
        input=src, capture_output=True, text=True, check=True,
    )
    return json.loads(proc.stdout)


def _walk(node, out: dict) -> None:
    """Collect the LAST (most fully-attributed — clang emits an earlier
    isImplicit builtin decl before the real header decl for functions it has
    a builtin for) FunctionDecl per targeted name."""
    if isinstance(node, dict):
        if node.get("kind") == "FunctionDecl" and node.get("name") in NAME_TO_HEADER:
            out[node["name"]] = node
        for v in node.values():
            _walk(v, out)
    elif isinstance(node, list):
        for v in node:
            _walk(v, out)


def ingest(conn) -> tuple[int, int, int]:
    """Returns (functions found, functions targeted, arg rows written)."""
    tu = _dump_ast()
    found: dict = {}
    _walk(tu, found)

    cur = conn.cursor()
    n_args = 0
    for name, decl in found.items():
        qual_type = decl.get("type", {}).get("qualType", "")
        variadic = 1 if decl.get("variadic") else 0
        ret_type = _split_return_and_params(qual_type)
        header = NAME_TO_HEADER[name]
        cur.execute(
            "INSERT OR REPLACE INTO posix_functions VALUES(?,?,?,?,?)",
            (name, header, ret_type, qual_type, variadic),
        )
        idx = 0
        for child in decl.get("inner", []):
            if child.get("kind") != "ParmVarDecl":
                continue
            arg_type = child.get("type", {}).get("qualType", "")
            cur.execute(
                "INSERT OR REPLACE INTO posix_function_args VALUES(?,?,?)",
                (name, idx, arg_type),
            )
            idx += 1
            n_args += 1
    conn.commit()
    return len(found), len(NAME_TO_HEADER), n_args
