/**
 * 全局设置面板分区注册表（Global Settings Section Registry）：
 * 允许插件向 SettingsView 左侧导航动态注册独立设置页签（如 ChatGPT SIWC 授权管理）。
 */
import React, { useCallback, useEffect, useState } from "react";
import { SiwcQuotaSnapshot } from "./nodeMenuRegistry";

export interface SettingsSectionSpec {
  id: string;
  label: string;
  order?: number;
  render: () => React.ReactNode;
}

const _SETTINGS_SECTIONS = new Map<string, SettingsSectionSpec>();

export function registerSettingsSection(spec: SettingsSectionSpec): void {
  if (!spec.id) return;
  _SETTINGS_SECTIONS.set(spec.id, spec);
}

export function unregisterSettingsSection(id: string): void {
  _SETTINGS_SECTIONS.delete(id);
}

export function listSettingsSections(): SettingsSectionSpec[] {
  return Array.from(_SETTINGS_SECTIONS.values()).sort(
    (a, b) => (a.order ?? 50) - (b.order ?? 50)
  );
}

// --- 内置插件设置页签：OpenAI Sign in with ChatGPT (SIWC) 授权与额度 ---

const SiwcAuthSettingsPanel: React.FC = () => {
  const [quota, setQuota] = useState<SiwcQuotaSnapshot | null>(null);
  const [loading, setLoading] = useState(false);
  const [authUrl, setAuthUrl] = useState("");
  const [callbackInput, setCallbackInput] = useState("");
  const [msg, setMsg] = useState("");
  const [err, setErr] = useState("");

  const refresh = useCallback(async () => {
    setLoading(true);
    setErr("");
    try {
      const r = await fetch("/api/harness/auth/siwc/quota");
      if (r.ok) {
        setQuota((await r.json()) as SiwcQuotaSnapshot);
      }
    } catch (e: any) {
      setErr(String(e?.message || e));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const startLogin = async () => {
    setErr("");
    setMsg("");
    try {
      const r = await fetch("/api/harness/auth/siwc/start", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      });
      const data = await r.json();
      if (!r.ok) throw new Error(data?.detail || "发起授权失败");
      setAuthUrl(String(data.authorize_url || ""));
      if (data.authorize_url) {
        window.open(data.authorize_url, "_blank", "noopener,noreferrer");
      }
      setMsg("已在新窗口打开 ChatGPT 授权页，完成后请将浏览器地址栏的完整回调 URL 粘贴到下方。");
    } catch (e: any) {
      setErr(String(e?.message || e));
    }
  };

  const submitCallback = async () => {
    if (!callbackInput.trim()) return;
    setErr("");
    setMsg("");
    try {
      const r = await fetch("/api/harness/auth/siwc/callback", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ callback_url: callbackInput.trim() }),
      });
      const data = await r.json();
      if (!r.ok) throw new Error(data?.detail || "回调兑换失败");
      setCallbackInput("");
      setAuthUrl("");
      setMsg("Sign in with ChatGPT 授权成功，凭据已安全保存在本机。");
      void refresh();
    } catch (e: any) {
      setErr(String(e?.message || e));
    }
  };

  const logout = async () => {
    setErr("");
    setMsg("");
    try {
      await fetch("/api/harness/auth/siwc/logout", { method: "POST" });
      setMsg("已清除本机 SIWC Token。");
      void refresh();
    } catch (e: any) {
      setErr(String(e?.message || e));
    }
  };

  return (
    <div className="space-y-4">
      <div className="flex items-start justify-between gap-4">
        <div className="min-w-0">
          <h2 className="text-base font-semibold text-zinc-900">ChatGPT / SIWC 本地 OAuth 授权</h2>
          <p className="text-xs text-zinc-500 mt-0.5">
            使用 OpenAI 官方 Sign in with ChatGPT（PKCE）在本机安全授权，节点选择 <code className="font-mono">provider: openai_siwc</code> 即可消耗个人 Plus / Pro 订阅额度。
          </p>
        </div>
        <button
          type="button"
          onClick={() => void refresh()}
          disabled={loading}
          className="px-3 py-1.5 rounded-lg border border-zinc-200 text-xs text-zinc-700 hover:bg-zinc-50 disabled:opacity-50 whitespace-nowrap shrink-0"
        >
          {loading ? "刷新中..." : "刷新状态"}
        </button>
      </div>

      <div className="rounded-xl border border-zinc-200 bg-white p-4 space-y-3">
        <div className="flex items-center justify-between text-xs">
          <div className="flex items-center gap-2">
            <span
              className={`w-2 h-2 rounded-full ${
                quota?.authenticated ? "bg-emerald-500" : "bg-zinc-300"
              }`}
            />
            <span className="font-medium text-zinc-800">
              {quota?.authenticated
                ? `已登录：${quota.account?.email || "ChatGPT 账号"}`
                : "未登录"}
            </span>
          </div>
          {quota?.plan_type && (
            <span className="px-2 py-0.5 rounded bg-emerald-50 border border-emerald-200 text-[11px] font-mono text-emerald-700">
              {quota.plan_type}
            </span>
          )}
        </div>

        {quota?.windows && quota.windows.length > 0 && (
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 pt-1">
            {quota.windows.map((w) => (
              <div key={w.id} className="p-2.5 rounded-lg bg-zinc-50 border border-zinc-200/80 space-y-1.5">
                <div className="flex items-center justify-between text-[11px]">
                  <span className="font-medium text-zinc-700">{w.label}</span>
                  <span className="font-mono text-zinc-600">剩余 {w.remaining_percent}%</span>
                </div>
                <div className="h-2 w-full rounded-full bg-zinc-200 overflow-hidden">
                  <div
                    className={`h-full rounded-full ${
                      w.remaining_percent <= 15
                        ? "bg-rose-500"
                        : w.remaining_percent <= 35
                        ? "bg-amber-500"
                        : "bg-emerald-500"
                    }`}
                    style={{ width: `${Math.min(100, Math.max(0, w.remaining_percent))}%` }}
                  />
                </div>
              </div>
            ))}
          </div>
        )}

        <div className="flex flex-wrap items-center gap-2 pt-2">
          <button
            type="button"
            onClick={() => void startLogin()}
            className="px-3.5 py-1.5 rounded-lg bg-emerald-600 text-white text-xs font-medium hover:bg-emerald-700"
          >
            Continue with ChatGPT（发起 OAuth）
          </button>
          {quota?.authenticated && (
            <button
              type="button"
              onClick={() => void logout()}
              className="px-3 py-1.5 rounded-lg border border-rose-200 text-rose-600 text-xs hover:bg-rose-50"
            >
              退出并清除本机 Token
            </button>
          )}
        </div>

        {authUrl && (
          <div className="pt-2 space-y-2 border-t border-zinc-100">
            <div className="text-[11px] text-zinc-500">
              授权后将浏览器地址栏完整回调链接（含 <code className="font-mono">code</code>、<code className="font-mono">state</code>、<code className="font-mono">client_id</code>）粘贴到下方：
            </div>
            <div className="flex gap-2">
              <input
                value={callbackInput}
                onChange={(e) => setCallbackInput(e.target.value)}
                placeholder="http://127.0.0.1:1455/auth/callback?code=...&state=...&client_id=..."
                className="flex-1 px-2.5 py-1.5 text-xs font-mono border border-zinc-200 rounded-lg focus:outline-none focus:ring-1 focus:ring-emerald-500"
              />
              <button
                type="button"
                onClick={() => void submitCallback()}
                className="px-3 py-1.5 rounded-lg bg-zinc-900 text-white text-xs hover:bg-zinc-800"
              >
                完成授权
              </button>
            </div>
          </div>
        )}

        {msg && <div className="text-xs text-emerald-700 bg-emerald-50 border border-emerald-200 rounded-lg px-3 py-2">{msg}</div>}
        {err && <div className="text-xs text-rose-700 bg-rose-50 border border-rose-200 rounded-lg px-3 py-2">{err}</div>}
      </div>
    </div>
  );
};

registerSettingsSection({
  id: "harness.siwc_auth",
  label: "ChatGPT / SIWC 授权",
  order: 30,
  render: () => <SiwcAuthSettingsPanel />,
});
