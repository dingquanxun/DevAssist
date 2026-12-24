import ast
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

IGNORE = {"__pycache__", ".DS_Store"}
BUILD_INFO = "build-info.json"
INSTALLED_SEG = os.path.join(".codex", "plugins", "cache")


def _guard(path, base):
    if path.is_symlink():
        raise ValueError("禁止跟随符号链接")
    resolved = path.resolve()
    try:
        resolved.relative_to(base)
    except ValueError as exc:
        raise ValueError("路径超出根目录边界") from exc
    return resolved


def _layout(root):
    base = Path(root).resolve()
    if not base.is_dir():
        raise ValueError("目标目录不存在")
    src_m = base / "adapters" / "codex" / "plugin.json"
    bnd_m = base / "plugin.json"
    if src_m.exists():
        return base, "source", src_m
    if bnd_m.exists():
        kind = "installed" if INSTALLED_SEG in str(base) else "bundle"
        return base, kind, bnd_m
    raise ValueError("缺少插件清单")


def _read_version(manifest, base):
    _guard(manifest, base)
    try:
        data = json.loads(manifest.read_text("utf-8"))
    except Exception as exc:
        raise ValueError("清单格式无效") from exc
    ver = data.get("version") if isinstance(data, dict) else None
    if not isinstance(ver, str) or not ver.strip():
        raise ValueError("清单缺少有效版本号")
    return ver.strip()


def _extract_commands(main_py, base):
    _guard(main_py, base)
    try:
        tree = ast.parse(main_py.read_text("utf-8"))
    except Exception as exc:
        raise ValueError("入口文件语法无效") from exc
    for node in tree.body:
        target = None
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
        elif isinstance(node, ast.AnnAssign):
            target = node.target
        if isinstance(target, ast.Name) and target.id == "COMMANDS" and isinstance(node.value, ast.Dict):
            keys = [k.value for k in node.value.keys if isinstance(k, ast.Constant) and isinstance(k.value, str)]
            if len(keys) != len(node.value.keys):
                raise ValueError("COMMANDS 包含非常量字符串键")
            return sorted(set(keys))
    raise ValueError("入口文件缺少 COMMANDS 字典定义")


def _collect_digest(base, manifest):
    main_py = base / "yunxiao_cli.py"
    core_dir = base / "yunxiao_core"
    skills_dir = base / "skills"
    if not (main_py.is_file() and core_dir.is_dir() and skills_dir.is_dir()):
        raise ValueError("插件目录结构不完整")
    files = [_guard(main_py, base), _guard(manifest, base)]
    # Older bundles have no standalone desktop configuration entry point.
    setup = base / "scripts"
    if setup.exists() or setup.is_symlink():
        _guard(setup, base)
        for name in ("configure_token.py", "start_codex.py"):
            config_file = setup / name
            if config_file.exists() or config_file.is_symlink():
                files.append(_guard(config_file, base))
    core_py = 0
    directories = [core_dir, skills_dir]
    hooks = base / "hooks"
    if hooks.exists() or hooks.is_symlink():
        _guard(hooks, base)
        if not hooks.is_dir():
            raise ValueError("插件 hooks 目录无效")
        directories.append(hooks)
    # New bundles include the icon next to their manifest. Older bundles have no assets.
    assets = manifest.parent / "assets"
    if assets.exists() or assets.is_symlink():
        _guard(assets, base)
        if not assets.is_dir():
            raise ValueError("插件资源目录无效")
        directories.append(assets)
    for sub in directories:
        _guard(sub, base)
        for cur, dirs, names in os.walk(sub, followlinks=False):
            cpath = Path(cur)
            _guard(cpath, base)
            dirs[:] = sorted(d for d in dirs if d not in IGNORE)
            for d in dirs:
                _guard(cpath / d, base)
            for name in sorted(names):
                if name in IGNORE or name.endswith(".pyc"):
                    continue
                fp = _guard(cpath / name, base)
                files.append(fp)
                core_py += int(sub == core_dir and name.endswith(".py"))
    if core_py == 0:
        raise ValueError("core 目录缺少 Python 模块")
    h = hashlib.sha256()
    for fp in sorted(set(files), key=lambda p: p.relative_to(base).as_posix()):
        rel = fp.relative_to(base).as_posix().encode("utf-8")
        h.update(rel + b"\0" + fp.read_bytes() + b"\0")
    return h.hexdigest()


def _git_head(root):
    try:
        res = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True,
                             text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return res.stdout.strip() if res.returncode == 0 and res.stdout.strip() else None


def inspect_build(root):
    base, kind, manifest = _layout(root)
    version = _read_version(manifest, base)
    commands = _extract_commands(base / "yunxiao_cli.py", base)
    digest = _collect_digest(base, manifest)
    src_commit, src_digest = None, None
    if kind == "source":
        status = "source"
        src_commit = _git_head(base)
    else:
        bi = base / BUILD_INFO
        if not bi.exists():
            status = "unverified"
        else:
            _guard(bi, base)
            try:
                meta = json.loads(bi.read_text("utf-8"))
            except Exception:
                meta = None
            if (isinstance(meta, dict) and isinstance(meta.get("sourceDigest"), str)
                    and re.fullmatch(r"[0-9a-f]{64}", meta["sourceDigest"])
                    and "sourceCommit" in meta
                    and (meta["sourceCommit"] is None or
                         re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", str(meta["sourceCommit"])))):
                src_commit = meta.get("sourceCommit")
                src_digest = meta.get("sourceDigest")
                status = "valid" if meta.get("digest") == digest and meta.get("version") == version else "modified"
            else:
                status = "modified"
    return {
        "path": str(base), "kind": kind, "version": version, "digest": digest,
        "sourceCommit": src_commit, "sourceDigest": src_digest, "status": status, "commands": commands,
    }


def write_build_info(src, bundle):
    s_info = inspect_build(src)
    b_info = inspect_build(bundle)
    if s_info["kind"] != "source" or b_info["kind"] == "source":
        raise ValueError("write_build_info 需要源码目录与打包目录")
    if s_info["version"] != b_info["version"] or s_info["commands"] != b_info["commands"]:
        raise ValueError("构建与源码版本或命令不一致")
    metadata = _guard(Path(bundle).resolve() / BUILD_INFO, Path(bundle).resolve())
    data = {
        "digest": b_info["digest"], "sourceCommit": s_info["sourceCommit"],
        "sourceDigest": s_info["digest"], "version": b_info["version"],
    }
    metadata.write_text(
        json.dumps(data, sort_keys=True, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    if inspect_build(bundle)["status"] != "valid":
        raise ValueError("构建信息自检失败")
    return data


def compare_builds(root, target):
    a, b = inspect_build(root), inspect_build(target)
    diffs = []
    if a["kind"] != "source" and a["status"] != "valid":
        diffs.append(f"基准状态异常: {a['status']}")
    if b["kind"] == "source":
        diffs.append("目标目录不能为源码目录")
    elif b["status"] != "valid":
        diffs.append(f"目标状态异常: {b['status']}")
    if a["version"] != b["version"]:
        diffs.append(f"版本不一致: {a['version']} != {b['version']}")
    missing = sorted(set(a["commands"]) - set(b["commands"]))
    extra = sorted(set(b["commands"]) - set(a["commands"]))
    if missing:
        diffs.append(f"目标缺少命令: {', '.join(missing)}")
    if extra:
        diffs.append(f"目标多出命令: {', '.join(extra)}")
    if a["kind"] == "source":
        if b["sourceDigest"] != a["digest"]:
            diffs.append("源码摘要与目标构建记录不一致")
    elif a["digest"] != b["digest"] or a["sourceDigest"] != b["sourceDigest"]:
        diffs.append("打包内容摘要不一致")
    if a["sourceCommit"] != b["sourceCommit"]:
        diffs.append("源提交不一致")
    return {"matches": not diffs, "differences": diffs, "missingCommands": missing, "source": a, "target": b}
