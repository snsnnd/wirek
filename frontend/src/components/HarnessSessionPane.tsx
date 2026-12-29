import React, { useCallback, useEffect, useMemo, useState } from "react";
import { Bot, Check, Copy, Database, GitBranch, Loader2, MessageSquare, RefreshCw, Settings, Sparkles, User, Wrench } from "lucide-react";
import { api, type HarnessSessionDetail } from "../api";
import { MarkdownView } from "./AgentOutputPanel";

interface HarnessSessionPaneProps {
  projectId: string;
  sessionId: string;
  fsTick?: { tick: number; changed: string[] };
  onOpenFlow?: (flowId: string) => void;
}

function contentText(m: any): string {
  if (typeof m?.content === "string") return m.content;
  if (typeof m?.content === "number" || typeof m?.content === "boolean") return String(m.content);
  if (m?.content != null) {
    try {
      return JSON.stringify(m.content, null, 2);
    } catch {
      return String(m.content);
    }
  }
  return "";
}

function systemText(s: any): string {
  if (typeof s === "string") return s;
  if (s && typeof s === "object") return String(s.text || s.content || "");
  return "";
}

export const HarnessSessionPane: React.FC<HarnessSessionPaneProps> = ({
  projectId,
  sessionId,
  fsTick,
  onOpenFlow,
}) => {
  const [detail, setDetail] = useState<HarnessSessionDetail | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [copiedId, setCopiedId] = useState(false);
  const [reloadNonce, setReloadNonce] = useState(0);

  const load = useCallback(async () => {
    if (!projectId || !sessionId) return;
    setLoading(true);
    setError("");
    try {
      const data = await api.getHarnessSession(projectId, sessionId);
      setDetail(data);
    } catch (err: any) {
      setError(err?.message || "加载会话记录失败");
    } finally {
      setLoading(false);
    }
  }, [projectId, sessionId]);

  useEffect(() => {
    setDetail(null);
    load();
  }, [load, reloadNonce]);

  useEffect(() => {
    if (!fsTick || fsTick.tick === 0) return;
    const target = `.harness/sessions/${sessionId}.json`;
    if ((fsTick.changed || []).some((c) => c === target || c.endsWith(`/sessions/${sessionId}.json`))) {
      load();
    }
  }, [fsTick, sessionId, load]);

  const messages = useMemo(() => (Array.isArray(detail?.messages) ? detail!.messages : []), [detail]);
  const systemBlocks = useMemo(
    () => (Array.isArray(detail?.system) ? detail!.system.map(systemText).filter(Boolean) : []),
    [detail]
  );
  const usage = detail?.usage && typeof detail.usage === "object" ? detail.usage : {};
  const inTok = Number(usage.input_tokens ?? usage.prompt_tokens ?? 0);
  const outTok = Number(usage.output_tokens ?? usage.completion_tokens ?? 0);
  const totalTok = Number(usage.total_tokens ?? inTok + outTok);
  const hasUsage = inTok > 0 || outTok > 0 || totalTok > 0;

  const copySessionId = () => {
    navigator.clipboard?.writeText(sessionId).catch(() => {});
    setCopiedId(true);
    setTimeout(() => setCopiedId(false), 1200);
  };

  return (
    <div className="flex-1 min-w-0 min-h-0 flex flex-col bg-zinc-50 overflow-hidden">
      <div className="px-4 py-2.5 bg-white border-b border-zinc-200 flex items-center justify-between gap-3 shrink-0">
        <div className="flex items-center gap-2 min-w-0 flex-wrap">
          <Bot className="w-4 h-4 text-violet-600 shrink-0" />
          <span className="text-sm font-semibold text-zinc-900">Harness 会话记录</span>
          <button
            type="button"
            onClick={copySessionId}
            title="复制 session_id"
            className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-violet-50 border border-violet-200 text-violet-700 font-mono text-[11px] hover:bg-violet-100"
          >
            {copiedId ? <Check className="w-3 h-3" /> : <Copy className="w-3 h-3" />}
            {sessionId}
          </button>
          {detail && (
            <>
              <span className="px-1.5 py-0.5 rounded bg-zinc-100 border border-zinc-200 text-zinc-600 font-mono text-[10.5px]">
                上下文 {detail.messages_count} 条
              </span>
              {detail.turns > 0 && (
                <span className="px-1.5 py-0.5 rounded bg-violet-50 border border-violet-200 text-violet-700 font-mono text-[10.5px]">
                  {detail.turns} 轮
                </span>
              )}
              {hasUsage && (
                <span className="px-1.5 py-0.5 rounded bg-zinc-100 text-zinc-600 font-mono text-[10.5px]">
                  ↑{inTok} ↓{outTok} · {totalTok} tok
                </span>
              )}
              {detail.updated_at && (
                <span className="text-[10.5px] font-mono text-zinc-400">{detail.updated_at}</span>
              )}
            </>
          )}
        </div>
        <div className="flex items-center gap-1.5 shrink-0">
          {detail?.flow_id && onOpenFlow && (
            <button
              type="button"
              onClick={() => onOpenFlow(detail.flow_id!)}
              title={`打开关联流程 ${detail.flow_id}`}
              className="inline-flex items-center gap-1 px-2 py-1 rounded-md bg-indigo-50 border border-indigo-200 text-[11px] text-indigo-700 hover:bg-indigo-100"
            >
              <GitBranch className="w-3 h-3" />
              打开关联流程
            </button>
          )}
          <button
            type="button"
            onClick={() => setReloadNonce((n) => n + 1)}
            disabled={loading}
            title="刷新会话记录"
            className="inline-flex items-center gap-1 px-2 py-1 rounded-md bg-white border border-zinc-200 text-[11px] text-zinc-600 hover:bg-zinc-100 disabled:opacity-50"
          >
            <RefreshCw className={`w-3 h-3 ${loading ? "animate-spin" : ""}`} />
            刷新
          </button>
        </div>
      </div>

      <div className="flex-1 overflow-y-auto px-5 py-4">
        <div className="mx-auto max-w-4xl space-y-4">
          {loading && !detail ? (
            <div className="flex items-center justify-center gap-2 py-16 text-xs text-zinc-400">
              <Loader2 className="w-4 h-4 animate-spin" />
              加载会话记录中...
            </div>
          ) : error ? (
            <div className="rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-xs text-rose-700">
              {error}
            </div>
          ) : !detail ? (
            <div className="flex flex-col items-center justify-center gap-2 py-16 text-xs text-zinc-400">
              <MessageSquare className="w-6 h-6 text-zinc-300" />
              会话记录为空
            </div>
          ) : (
            <>
              {systemBlocks.length > 0 && (
                <details className="rounded-xl border border-zinc-200 bg-white/80 px-4 py-2.5 text-[11.5px] text-zinc-600">
                  <summary className="cursor-pointer select-none text-[10.5px] font-semibold uppercase tracking-wider text-zinc-400 flex items-center gap-1.5">
                    <Settings className="w-3 h-3" />
                    System / 能力上下文（{systemBlocks.length} 段）
                  </summary>
                  <div className="mt-2 space-y-2">
                    {systemBlocks.map((txt, i) => (
                      <pre
                        key={i}
                        className="whitespace-pre-wrap break-words font-mono text-[11px] leading-relaxed text-zinc-600 bg-zinc-50 border border-zinc-100 rounded-lg p-2.5"
                      >
                        {txt}
                      </pre>
                    ))}
                  </div>
                </details>
              )}

              {messages.length === 0 ? (
                <div className="flex flex-col items-center justify-center gap-2 py-16 text-xs text-zinc-400">
                  <MessageSquare className="w-6 h-6 text-zinc-300" />
                  该会话暂无消息
                </div>
              ) : (
                messages.map((m, idx) => {
                  const role = String(m?.role || "user");
                  const text = contentText(m);
                  if (role === "user") {
                    return (
                      <div key={idx} className="flex items-start gap-2.5 justify-end">
                        <div className="max-w-[82%] rounded-2xl rounded-tr-sm bg-zinc-900 text-white px-4 py-2.5 text-[12.5px] leading-relaxed whitespace-pre-wrap shadow-xs">
                          {text}
                        </div>
                        <div className="w-7 h-7 rounded-full bg-zinc-200 flex items-center justify-center shrink-0 mt-0.5">
                          <User className="w-3.5 h-3.5 text-zinc-600" />
                        </div>
                      </div>
                    );
                  }
                  if (role === "assistant") {
                    const toolCalls = Array.isArray(m?.tool_calls) ? m.tool_calls : [];
                    return (
                      <div key={idx} className="flex items-start gap-2.5">
                        <div className="w-7 h-7 rounded-full bg-violet-100 text-violet-700 flex items-center justify-center shrink-0 mt-0.5">
                          <Sparkles className="w-3.5 h-3.5" />
                        </div>
                        <div className="flex-1 min-w-0 space-y-2">
                          {m?.thinking && (
                            <details className="rounded-lg border border-violet-200/70 bg-violet-50/40 px-3 py-2 text-[11.5px] text-zinc-600">
                              <summary className="cursor-pointer select-none font-medium text-violet-700">
                                思考过程
                              </summary>
                              <div className="mt-1.5 whitespace-pre-wrap leading-relaxed">{String(m.thinking)}</div>
                            </details>
                          )}
                          {toolCalls.length > 0 && (
                            <div className="rounded-xl border border-zinc-200 bg-white px-3 py-2 space-y-1.5">
                              <div className="text-[10.5px] font-semibold text-zinc-500 flex items-center gap-1">
                                <Wrench className="w-3 h-3" />
                                工具调用 ({toolCalls.length})
                              </div>
                              {toolCalls.map((tc: any, ti: number) => (
                                <div key={ti} className="rounded-lg bg-zinc-50 border border-zinc-100 px-2.5 py-1.5 text-[11px] font-mono">
                                  <div className="font-semibold text-indigo-700">{String(tc?.name || tc?.function?.name || "tool")}</div>
                                  <div className="text-zinc-500 break-all mt-0.5">
                                    {typeof tc?.arguments === "string"
                                      ? tc.arguments
                                      : JSON.stringify(tc?.arguments ?? tc?.function?.arguments ?? {}, null, 2)}
                                  </div>
                                </div>
                              ))}
                            </div>
                          )}
                          {text.trim() && (
                            <div className="rounded-2xl rounded-tl-sm bg-white border border-zinc-200/90 px-4 py-3.5 shadow-xs">
                              <MarkdownView content={text} />
                            </div>
                          )}
                        </div>
                      </div>
                    );
                  }
                  return (
                    <div key={idx} className="flex items-start gap-2.5">
                      <div className="w-7 h-7 rounded-full bg-zinc-100 text-zinc-500 flex items-center justify-center shrink-0 mt-0.5">
                        <Database className="w-3.5 h-3.5" />
                      </div>
                      <div className="flex-1 min-w-0 rounded-xl bg-white border border-zinc-200/80 px-3 py-2">
                        <div className="text-[10.5px] font-mono text-zinc-400 mb-1">
                          {String(m?.name || role)}
                          {m?.tool_call_id ? ` · ${m.tool_call_id}` : ""}
                        </div>
                        <pre className="whitespace-pre-wrap break-all font-mono text-[11px] leading-relaxed text-zinc-700">
                          {text}
                        </pre>
                      </div>
                    </div>
                  );
                })
              )}
            </>
          )}
        </div>
      </div>
    </div>
  );
};
