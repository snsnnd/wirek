# -*- coding: utf-8 -*-
"""内核密钥引用通道测试：引用可传播、明文只在边界出现。"""
from __future__ import annotations

import os
import unittest

from wirek.core.context import RunContext
from wirek.core.secrets import (
    SecretProvider,
    SecretResolutionError,
    contains_secret_ref,
    is_secret_ref,
    parse_secret_ref,
    register_secret_provider,
    resolve_secret_ref,
    resolve_secret_refs,
)


class _DictProvider(SecretProvider):
    name = "dict"

    def __init__(self, data: dict[str, str]) -> None:
        self.data = dict(data)
        self.hits: list[str] = []

    def resolve(self, name: str) -> str | None:
        self.hits.append(name)
        return self.data.get(name)


class TestSecretRefParsing(unittest.TestCase):
    def test_parse_provider_and_name(self) -> None:
        ref = parse_secret_ref("secret://vault/mail_password")
        self.assertIsNotNone(ref)
        self.assertEqual(ref.provider, "vault")
        self.assertEqual(ref.name, "mail_password")

    def test_default_provider_is_env(self) -> None:
        ref = parse_secret_ref("secret://API_KEY")
        self.assertEqual((ref.provider, ref.name), ("env", "API_KEY"))

    def test_plain_string_is_not_a_ref(self) -> None:
        self.assertFalse(is_secret_ref("hello"))
        self.assertFalse(is_secret_ref("Bearer secret://x/y"))
        self.assertIsNone(parse_secret_ref("secret://"))


class TestSecretResolution(unittest.TestCase):
    def test_env_provider_resolves(self) -> None:
        os.environ["WIREK_TEST_SECRET"] = "s3cr3t"
        try:
            self.assertEqual(resolve_secret_ref("secret://env/WIREK_TEST_SECRET"), "s3cr3t")
        finally:
            os.environ.pop("WIREK_TEST_SECRET", None)

    def test_missing_secret_raises_readable_error(self) -> None:
        with self.assertRaises(SecretResolutionError) as cm:
            resolve_secret_ref("secret://env/WIREK_NOT_SET_XYZ")
        self.assertIn("密钥不存在", str(cm.exception))

    def test_unknown_provider_raises(self) -> None:
        with self.assertRaises(SecretResolutionError) as cm:
            resolve_secret_ref("secret://nope/x")
        self.assertIn("未注册的密钥来源", str(cm.exception))

    def test_nested_resolution_keeps_input_untouched(self) -> None:
        register_secret_provider(_DictProvider({"token": "abc123"}))
        original = {"headers": {"Authorization": "secret://dict/token"}, "list": ["secret://dict/token"]}
        resolved = resolve_secret_refs(original)
        self.assertEqual(resolved["headers"]["Authorization"], "abc123")
        self.assertEqual(resolved["list"], ["abc123"])
        # 入参保持引用，保证步骤记录里不会出现明文
        self.assertEqual(original["headers"]["Authorization"], "secret://dict/token")
        self.assertTrue(contains_secret_ref(original))


class TestContextSecretScrubbing(unittest.TestCase):
    def test_resolved_plaintext_is_scrubbed_from_output(self) -> None:
        register_secret_provider(_DictProvider({"k": "top-secret-value"}))
        ctx = RunContext(run_id="r1", initial_vars={})
        ctx.resolve_secrets({"h": "secret://dict/k"})
        self.assertEqual(ctx.scrub_secrets("token=top-secret-value end"), "token=*** end")

    def test_branches_share_scrub_registry(self) -> None:
        register_secret_provider(_DictProvider({"k": "branch-secret"}))
        ctx = RunContext(run_id="r1", initial_vars={})
        child = ctx.spawn_branch()
        child.resolve_secrets("secret://dict/k")
        self.assertEqual(ctx.scrub_secrets("x branch-secret y"), "x *** y")


if __name__ == "__main__":
    unittest.main()
