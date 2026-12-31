# -*- coding: utf-8 -*-
"""密钥引用通道（内核能力）。

变量的黑板是全流程可读的，明文密钥一旦写进黑板就等于对所有节点、所有并行分支、
所有输出通道公开。这里提供「引用式密钥」：黑板上只保存 `secret://<provider>/<name>`
这样的引用，明文只在真正使用的边界（发 HTTP 请求、注入环境变量……）由 provider 解析。

三层区分：
  - 引用（ref）：可以自由传播、写进日志、进复现包，本身不含敏感信息
  - 解析（resolve）：只在边界发生，集中在一处，便于审计与脱敏
  - 明文（plain）：不进入变量黑板，只在调用瞬间存在于局部变量

约定：引用必须**独占整个字符串**，不做子串替换，避免 `Bearer secret://x` 这类
写法造成语义歧义（需要拼接时由节点在解析后自行拼接）。
"""
from __future__ import annotations

import os
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

SECRET_SCHEME = "secret://"


class SecretResolutionError(RuntimeError):
    """密钥引用无法解析（provider 缺失或键不存在）。"""


@dataclass(frozen=True)
class SecretRef:
    """一条密钥引用。"""

    provider: str
    name: str

    def __str__(self) -> str:
        return f"{SECRET_SCHEME}{self.provider}/{self.name}"


def parse_secret_ref(value: Any) -> SecretRef | None:
    """解析 `secret://provider/name`，不是引用则返回 None。"""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text.startswith(SECRET_SCHEME):
        return None
    body = text[len(SECRET_SCHEME):].strip()
    if not body:
        return None
    if "/" in body:
        provider, _, name = body.partition("/")
    else:
        provider, name = "env", body
    provider = provider.strip()
    name = name.strip()
    if not provider or not name:
        return None
    return SecretRef(provider=provider, name=name)


def is_secret_ref(value: Any) -> bool:
    """是否是密钥引用。"""
    return parse_secret_ref(value) is not None


def contains_secret_ref(value: Any) -> bool:
    """递归判断结构里是否含密钥引用。"""
    if is_secret_ref(value):
        return True
    if isinstance(value, dict):
        return any(contains_secret_ref(v) for v in value.values())
    if isinstance(value, (list, tuple)):
        return any(contains_secret_ref(v) for v in value)
    return False


class SecretProvider(ABC):
    """密钥来源契约。内核只依赖这一个方法。"""

    name: str = ""

    @abstractmethod
    def resolve(self, name: str) -> str | None:
        """返回明文；不存在时返回 None（由内核统一转成可读错误）。"""


class EnvSecretProvider(SecretProvider):
    """默认 provider：从进程环境变量读取。"""

    name = "env"

    def resolve(self, name: str) -> str | None:
        return os.environ.get(name)


_PROVIDERS: dict[str, SecretProvider] = {"env": EnvSecretProvider()}


def register_secret_provider(provider: SecretProvider) -> None:
    """注册/覆盖一个密钥来源。"""
    if provider is None or not getattr(provider, "name", ""):
        raise ValueError("provider 缺少 name")
    _PROVIDERS[str(provider.name)] = provider


def get_secret_provider(name: str) -> SecretProvider | None:
    """取用已注册的 provider。"""
    return _PROVIDERS.get(str(name or "").strip())


def list_secret_providers() -> list[str]:
    """已注册的 provider 名列表。"""
    return sorted(_PROVIDERS)


def resolve_secret_ref(value: Any) -> str:
    """把一条引用解析成明文；失败抛 SecretResolutionError。"""
    ref = parse_secret_ref(value)
    if ref is None:
        raise SecretResolutionError(f"不是合法的密钥引用: {value!r}")
    provider = get_secret_provider(ref.provider)
    if provider is None:
        raise SecretResolutionError(
            f"未注册的密钥来源 {ref.provider!r}（可用: {', '.join(list_secret_providers())}）"
        )
    plain = provider.resolve(ref.name)
    if plain is None:
        raise SecretResolutionError(f"密钥不存在: {ref}（来源 {ref.provider}）")
    return str(plain)


def resolve_secret_refs(value: Any, *, ctx: Any = None) -> Any:
    """递归解析结构中的引用，返回新结构（不修改入参）。

    只在需要的边界调用；解析出的明文会被登记到 ctx，供输出脱敏使用。
    """
    if is_secret_ref(value):
        plain = resolve_secret_ref(value)
        if ctx is not None and hasattr(ctx, "note_secret"):
            try:
                ctx.note_secret(plain)
            except Exception:
                pass
        return plain
    if isinstance(value, dict):
        return {k: resolve_secret_refs(v, ctx=ctx) for k, v in value.items()}
    if isinstance(value, list):
        return [resolve_secret_refs(v, ctx=ctx) for v in value]
    if isinstance(value, tuple):
        return tuple(resolve_secret_refs(v, ctx=ctx) for v in value)
    return value
