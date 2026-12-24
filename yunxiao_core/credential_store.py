"""Use a separate OS credential for each service, with no plaintext fallback."""
import ctypes as ct
import subprocess
import sys

SERVICE = "com.github.dingquanxun.yunxiao-plugin"
ACCOUNT = "codex-desktop"


def _mac(action, data, account):
    # Use SecItem so the secret never appears in a process argument or shell.
    sec = ct.CDLL("/System/Library/Frameworks/Security.framework/Security")
    cf = ct.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    ptr, size = ct.c_void_p, ct.c_long
    cf.CFDictionaryCreateMutable.restype = ptr
    cf.CFDictionarySetValue.argtypes = [ptr, ptr, ptr]
    cf.CFDictionarySetValue.restype = None
    cf.CFStringCreateWithCString.restype = ptr
    cf.CFDataCreate.restype = ptr
    cf.CFDataGetBytePtr.argtypes = [ptr]
    cf.CFDataGetBytePtr.restype = ptr
    cf.CFDataGetLength.argtypes = [ptr]
    cf.CFDataGetLength.restype = size
    cf.CFRelease.argtypes = [ptr]
    cf.CFRelease.restype = None
    owned = []

    def retain(value):
        if not value:
            raise OSError("Keychain allocation failed")
        owned.append(value)
        return value

    def dictionary():
        return retain(cf.CFDictionaryCreateMutable(
            None, size(0), ct.byref(ct.c_byte.in_dll(cf, "kCFTypeDictionaryKeyCallBacks")),
            ct.byref(ct.c_byte.in_dll(cf, "kCFTypeDictionaryValueCallBacks"))))

    def put(target, key, value):
        cf.CFDictionarySetValue(target, ptr.in_dll(sec, key), value)

    try:
        query = dictionary()
        put(query, "kSecClass", ptr.in_dll(sec, "kSecClassGenericPassword"))
        for key, text in (("kSecAttrService", SERVICE), ("kSecAttrAccount", account)):
            put(query, key, retain(cf.CFStringCreateWithCString(None, text.encode(), 0x08000100)))
        if action == "read":
            put(query, "kSecReturnData", ptr.in_dll(cf, "kCFBooleanTrue"))
            result = ptr()
            status = sec.SecItemCopyMatching(ptr(query), ct.byref(result))
            if status == 0:
                retain(result)
                return ct.string_at(cf.CFDataGetBytePtr(result), cf.CFDataGetLength(result))
        elif action == "write":
            value = retain(cf.CFDataCreate(None, data, size(len(data))))
            update = dictionary()
            put(update, "kSecValueData", value)
            status = sec.SecItemUpdate(ptr(query), ptr(update))
            if status == -25300:  # errSecItemNotFound
                put(query, "kSecValueData", value)
                status = sec.SecItemAdd(ptr(query), None)
        else:
            status = sec.SecItemDelete(ptr(query))
            if status == -25300:
                return
        if status:
            raise OSError("Keychain unavailable")
    finally:
        for item in reversed(owned):
            cf.CFRelease(item)


def _windows(action, data, account):
    from ctypes import wintypes as wt

    class Credential(ct.Structure):
        _fields_ = [("Flags", wt.DWORD), ("Type", wt.DWORD), ("TargetName", wt.LPWSTR),
                    ("Comment", wt.LPWSTR), ("LastWritten", wt.FILETIME),
                    ("CredentialBlobSize", wt.DWORD), ("CredentialBlob", ct.c_void_p),
                    ("Persist", wt.DWORD), ("AttributeCount", wt.DWORD),
                    ("Attributes", ct.c_void_p), ("TargetAlias", wt.LPWSTR), ("UserName", wt.LPWSTR)]

    api = ct.WinDLL("Advapi32", use_last_error=True)
    target = SERVICE + "/" + account
    generic, local_machine = 1, 2
    if action == "read":
        result = ct.POINTER(Credential)()
        if not api.CredReadW(target, generic, 0, ct.byref(result)):
            raise OSError("Credential Manager unavailable")
        try:
            return ct.string_at(result.contents.CredentialBlob, result.contents.CredentialBlobSize)
        finally:
            api.CredFree(result)
    if action == "write":
        buf = ct.create_string_buffer(data)
        item = Credential(Type=generic, TargetName=target, UserName=ACCOUNT, Persist=local_machine,
                          CredentialBlobSize=len(data), CredentialBlob=ct.addressof(buf))
        if not api.CredWriteW(ct.byref(item), 0):
            raise OSError("Could not save credential")
    elif not api.CredDeleteW(target, generic, 0) and ct.get_last_error() != 1168:
        raise OSError("Could not clear credential")


def _linux(action, data, account):
    op = {"write": ["store", "--label=DevAssist " + account], "read": ["lookup"], "delete": ["clear"]}
    result = subprocess.run(
        ["/usr/bin/secret-tool", *op[action], "service", SERVICE, "account", account],
        input=data, capture_output=True, check=True, timeout=30)
    if action == "read":
        return result.stdout.rstrip(b"\n")


def diagnostic_credential(action, data=b"", *, service, environment):
    if service not in ("elasticsearch", "langfuse") or environment not in ("uat", "test", "production"):
        raise ValueError("Invalid diagnostic credential")
    return _access(action, data, f"{ACCOUNT}-{service}-{environment}")


def credential(action, data=b"", *, service="yunxiao"):
    if service not in ("yunxiao", "gitlab", "jenkins", "usage"):
        raise ValueError("Invalid credential service")
    # Keep the original account name so existing Yunxiao logins remain usable.
    account = ACCOUNT if service == "yunxiao" else ACCOUNT + "-" + service
    return _access(action, data, account)


def _access(action, data, account):
    if action not in ("read", "write", "delete"):
        raise ValueError("Invalid credential operation")
    backend = {"darwin": _mac, "win32": _windows, "linux": _linux}.get(sys.platform)
    if backend is None:
        raise RuntimeError("此系统暂不支持桌面凭据存储。")
    try:
        return backend(action, data, account)
    except (OSError, ValueError, AttributeError, subprocess.SubprocessError):
        raise RuntimeError("无法访问系统凭据库。请检查是否解锁或授权，Linux 还需 secret-tool 和 Secret Service。") from None
