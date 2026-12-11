"""Edit the same non-secret model catalog used by the CLI."""

import os
from pathlib import Path
import tomllib
from uuid import uuid4

import tomlkit
from pydantic import ValidationError

from simple_ar.core.artifacts import write_atomically
from simple_ar.core.locking import SessionFileLock
from simple_ar.integrations.model_credentials import write_key
from simple_ar.integrations.model_profiles import ModelCatalog, default_catalog_path


def settings_path() -> Path:
    return Path(os.environ.get("SIMPLE_AR_MODELS_CONFIG") or default_catalog_path()).expanduser().resolve()


def read_settings(path: Path) -> tuple[bytes, ModelCatalog | None]:
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return b"", None
    try:
        return raw, ModelCatalog.model_validate(tomllib.loads(raw.decode("utf-8")))
    except (ValueError, TypeError):
        raise ValueError("模型目录格式不合法，请先修正 models.toml。") from None


def save_profile(path: Path, original: bytes, *, name: str, endpoint: str, model: str,
                 reference: str = "", key: str = "", default: bool = False,
                 env_file: Path | None = None) -> None:
    name, endpoint, model, reference = (value.strip() for value in (name, endpoint, model, reference))
    if not name:
        raise ValueError("请输入连接名称。")
    with SessionFileLock(path.with_name(path.name + ".lock")):
        raw, catalog = read_settings(path)
        if raw != original:
            raise ValueError("模型目录已变化，请重新打开设置。")
        document = tomlkit.parse(raw.decode("utf-8")) if catalog else tomlkit.document()
        if not catalog:
            document["version"] = 1
            document["profiles"] = tomlkit.table()
        profiles = document["profiles"]
        if name not in profiles:
            profiles[name] = tomlkit.table()
            profiles[name]["api"] = "openai_chat"
            profiles[name]["capabilities"] = ["text", "code"]
        profile = profiles[name]
        profile["base_url"] = endpoint
        profile["model"] = model
        profile["api_key_env"] = reference or profile.get("api_key_env") or ("SAR_KEY_" + uuid4().hex.upper())
        if default or not catalog:
            if "routes" not in document:
                document["routes"] = tomlkit.table()
            document["routes"]["text"] = name
            if not catalog:
                document["routes"]["default"] = name
        updated = tomlkit.dumps(document)
        try:
            validated = ModelCatalog.model_validate(tomllib.loads(updated)).profiles[name]
        except ValidationError as exc:
            fields = ", ".join(str(row["loc"][-1]) for row in exc.errors())
            raise ValueError(f"连接配置不合法，请检查 {fields}。") from None
        if (default or not catalog) and (validated.api != "openai_chat" or "text" not in validated.capabilities):
            raise ValueError("桌面任务的默认模型需要支持 Chat 文本调用。")
        if key:
            if env_file is not None:
                from simple_ar.integrations.local_env import upsert_local_env

                upsert_local_env(env_file, validated.api_key_env, key)
            else:
                if os.environ.get(validated.api_key_env, "").strip():
                    raise ValueError("该变量已由环境提供，请在环境中轮换 Key，或为新连接使用独立凭据名称。")
                write_key(validated.api_key_env, validated.base_url, key)
        write_atomically(path, updated)


def delete_profile(path: Path, original: bytes, *, name: str) -> None:
    """Remove a model profile from models.toml atomically and keep [routes] valid."""
    name = name.strip()
    if not name:
        raise ValueError("请指定要删除的连接名称。")
    with SessionFileLock(path.with_name(path.name + ".lock")):
        raw, catalog = read_settings(path)
        if raw != original:
            raise ValueError("模型目录已变化，请重新打开设置。")
        if not catalog or name not in catalog.profiles:
            raise ValueError(f"连接 {name!r} 不存在。")
        if len(catalog.profiles) <= 1:
            raise ValueError("至少需要保留一个模型连接，无法删除最后一个配置。")
        document = tomlkit.parse(raw.decode("utf-8"))
        del document["profiles"][name]
        remaining = list(document["profiles"].keys())
        fallback_text = next(
            (
                pname
                for pname in remaining
                if catalog.profiles[pname].api == "openai_chat"
                and "text" in catalog.profiles[pname].capabilities
            ),
            remaining[0],
        )
        if "routes" in document:
            routes = document["routes"]
            for rkey in list(routes.keys()):
                if routes[rkey] == name:
                    if rkey in {"text", "default"}:
                        routes[rkey] = fallback_text
                    else:
                        del routes[rkey]
        updated = tomlkit.dumps(document)
        try:
            ModelCatalog.model_validate(tomllib.loads(updated))
        except ValidationError as exc:
            fields = ", ".join(str(row["loc"][-1]) for row in exc.errors())
            raise ValueError(f"删除后目录校验失败，请检查 {fields}。") from None
        write_atomically(path, updated)


_EDITABLE_ROUTES = ("text", "vision", "review", "writing", "code", "image")


def save_routes(path: Path, original: bytes, *, routes: dict[str, str | None]) -> None:
    """Update role-based `[routes]` in models.toml atomically with full catalog validation."""
    with SessionFileLock(path.with_name(path.name + ".lock")):
        raw, catalog = read_settings(path)
        if raw != original:
            raise ValueError("模型目录已变化，请重新打开设置。")
        if not catalog:
            raise ValueError("请先至少创建一个模型连接，再配置分角色路由。")
        document = tomlkit.parse(raw.decode("utf-8"))
        if "routes" not in document:
            document["routes"] = tomlkit.table()
        route_table = document["routes"]
        for role in _EDITABLE_ROUTES:
            if role not in routes:
                continue
            target = str(routes.get(role) or "").strip()
            if not target:
                if role == "text":
                    raise ValueError("默认文本路由（text）不能为空。")
                if role in route_table:
                    del route_table[role]
            else:
                if target not in catalog.profiles:
                    raise ValueError(f"路由 {role} 指向的连接 {target!r} 不存在。")
                route_table[role] = target
        updated = tomlkit.dumps(document)
        try:
            ModelCatalog.model_validate(tomllib.loads(updated))
        except ValidationError as exc:
            fields = ", ".join(str(row["loc"][-1]) for row in exc.errors())
            raise ValueError(f"路由配置不合法，请检查 {fields}。") from None
        write_atomically(path, updated)
