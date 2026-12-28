import React, { useEffect, useMemo, useState } from "react";
import { createPortal } from "react-dom";
import {
  AlertCircle,
  Brain,
  Check,
  ChevronDown,
  ChevronRight,
  Copy,
  Maximize2,
  MessageSquare,
  Terminal,
  Wrench,
  X,
} from "lucide-react";

export interface AgentActionItem {
  id?: string;
  tool: string;
  input?: any;
  output?: string;
  is_error?: boolean;
  status?: string;
}

export interface AgentTraceItem {
  type: "thinking" | "action" | "text";
  text?: string;
  action?: AgentActionItem;
}

export interface AgentOutputData {
  harness: string;
  exit_code?: number;
  text?: string;
  data?: any;
  thinking?: string[];
  actions?: AgentActionItem[];
  trace?: AgentTraceItem[];
  session_id?: string;
  usage?: Record<string, any>;
  duration_ms?: number;
  streaming?: boolean;
}

export function isAgentOutput(val: any): val is AgentOutputData {
  if (!val || typeof val !== "object" || Array.isArray(val)) return false;
  if (typeof val.harness !== "string" || !val.harness.trim()) return false;
  return (
    typeof val.text === "string" ||
    Array.isArray(val.actions) ||
    Array.isArray(val.thinking) ||
    Array.isArray(val.trace)
  );
}

function buildTraceItems(data: AgentOutputData): AgentTraceItem[] {
  if (Array.isArray(data.trace) && data.trace.length > 0) {
    return data.trace;
  }
  const fallback: AgentTraceItem[] = [];
  if (Array.isArray(data.thinking)) {
    for (const th of data.thinking) {
      if (th) fallback.push({ type: "thinking", text: String(th) });
    }
  }
  if (Array.isArray(data.actions)) {
    for (const act of data.actions) {
      if (act) fallback.push({ type: "action", action: act });
    }
  }
  return fallback;
}

function renderInlineMarkdown(line: string, keyPrefix: string): React.ReactNode[] {
  const nodes: React.ReactNode[] = [];
  const regex = /(`[^`]+`|\*\*[^*]+\*\*|\[[^\]]+\]\(https?:\/\/[^)]+\))/g;
  let lastIdx = 0;
  let match: RegExpExecArray | null;
  let idx = 0;
  while ((match = regex.exec(line)) !== null) {
    if (match.index > lastIdx) {
      nodes.push(line.slice(lastIdx, match.index));
    }
    const token = match[0];
    if (token.startsWith("`") && token.endsWith("`")) {
      nodes.push(
        <code
          key={`${keyPrefix}_c_${idx++}`}
          className="px-1 py-0.5 rounded bg-zinc-100 text-indigo-700 font-mono text-[10.5px]"
        >
          {token.slice(1, -1)}
        </code>
      );
    } else if (token.startsWith("**") && token.endsWith("**")) {
      nodes.push(
        <strong key={`${keyPrefix}_b_${idx++}`} className="font-semibold text-zinc-900">
          {token.slice(2, -2)}
        </strong>
      );
    } else if (token.startsWith("[")) {
      const m = /^\[([^\]]+)\]\((https?:\/\/[^)]+)\)$/.exec(token);
      if (m) {
        nodes.push(
          <a
            key={`${keyPrefix}_a_${idx++}`}
            href={m[2]}
            target="_blank"
            rel="noopener noreferrer"
            className="text-indigo-600 underline hover:text-indigo-800"
          >
            {m[1]}
          </a>
        );
      } else {
        nodes.push(token);
      }
    }
    lastIdx = match.index + token.length;
  }
  if (lastIdx < line.length) {
    nodes.push(line.slice(lastIdx));
  }
  return nodes;
}

const MarkdownView: React.FC<{ content: string; onCopy?: (t: string) => void }> = ({
  content,
  onCopy,
}) => {
  const [copiedBlock, setCopiedBlock] = useState<number | null>(null);
  const lines = String(content || "").replace(/\r\n/g, "\n").split("\n");
  const elements: React.ReactNode[] = [];

  let i = 0;
  let blockKey = 0;
  while (i < lines.length) {
    const line = lines[i];

    if (line.trimStart().startsWith("```")) {
      const lang = line.trim().slice(3).trim();
      const codeLines: string[] = [];
      i++;
      while (i < lines.length && !lines[i].trimStart().startsWith("```")) {
        codeLines.push(lines[i]);
        i++;
      }
      if (i < lines.length) i++;
      const codeText = codeLines.join("\n");
      const curIdx = blockKey++;
      elements.push(
        <div
          key={`code_${curIdx}`}
          className="rounded-lg border border-zinc-200 bg-zinc-900 text-zinc-100 overflow-hidden my-1.5"
        >
          <div className="flex items-center justify-between px-2.5 py-1 bg-zinc-800/90 text-[10px] text-zinc-400">
            <span className="font-mono">{lang || "code"}</span>
            <button
              type="button"
              onClick={() => {
                navigator.clipboard?.writeText(codeText).catch(() => {});
                setCopiedBlock(curIdx);
                setTimeout(() => setCopiedBlock(null), 1200);
                onCopy?.(codeText);
              }}
              className="inline-flex items-center gap-1 hover:text-white"
            >
              {copiedBlock === curIdx ? (
                <Check className="w-3 h-3 text-emerald-400" />
              ) : (
                <Copy className="w-3 h-3" />
              )}
              {copiedBlock === curIdx ? "已复制" : "复制"}
            </button>
          </div>
          <pre className="p-2.5 text-[11px] font-mono overflow-x-auto leading-relaxed">
            {codeText}
          </pre>
        </div>
      );
      continue;
    }

    if (!line.trim()) {
      i++;
      continue;
    }

    const hMatch = /^(#{1,4})\s+(.+)$/.exec(line);
    if (hMatch) {
      const level = hMatch[1].length;
      const cls =
        level === 1
          ? "text-[14px] font-semibold text-zinc-900 mt-2 mb-1"
          : level === 2
            ? "text-[13px] font-semibold text-zinc-900 mt-2 mb-1"
            : "text-[12px] font-semibold text-zinc-800 mt-1.5 mb-0.5";
      elements.push(
        <div key={`h_${blockKey++}`} className={cls}>
          {renderInlineMarkdown(hMatch[2], `h_${blockKey}`)}
        </div>
      );
      i++;
      continue;
    }

    if (line.trimStart().startsWith("> ")) {
      const qLines: string[] = [];
      while (i < lines.length && lines[i].trimStart().startsWith("> ")) {
        qLines.push(lines[i].trimStart().slice(2));
        i++;
      }
      elements.push(
        <blockquote
          key={`q_${blockKey++}`}
          className="border-l-2 border-indigo-300 pl-2.5 py-0.5 my-1 text-zinc-600 text-[11.5px] bg-indigo-50/30 rounded-r"
        >
          {qLines.map((ql, qi) => (
            <div key={qi}>{renderInlineMarkdown(ql, `q_${blockKey}_${qi}`)}</div>
          ))}
        </blockquote>
      );
      continue;
    }

    if (/^\s*[-*+]\s+/.test(line)) {
      const items: string[] = [];
      while (i < lines.length && /^\s*[-*+]\s+/.test(lines[i])) {
        items.push(lines[i].replace(/^\s*[-*+]\s+/, ""));
        i++;
      }
      elements.push(
        <ul key={`ul_${blockKey++}`} className="list-disc pl-4 space-y-0.5 my-1 text-[11.5px] text-zinc-700">
          {items.map((it, ii) => (
            <li key={ii} className="leading-relaxed">
              {renderInlineMarkdown(it, `ul_${blockKey}_${ii}`)}
            </li>
          ))}
        </ul>
      );
      continue;
    }

    if (/^\s*\d+\.\s+/.test(line)) {
      const items: string[] = [];
      while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
        items.push(lines[i].replace(/^\s*\d+\.\s+/, ""));
        i++;
      }
      elements.push(
        <ol key={`ol_${blockKey++}`} className="list-decimal pl-4 space-y-0.5 my-1 text-[11.5px] text-zinc-700">
          {items.map((it, ii) => (
            <li key={ii} className="leading-relaxed">
              {renderInlineMarkdown(it, `ol_${blockKey}_${ii}`)}
            </li>
          ))}
        </ol>
      );
      continue;
    }

    const pLines: string[] = [];
    while (
      i < lines.length &&
      lines[i].trim() &&
      !lines[i].trimStart().startsWith("```") &&
      !/^(#{1,4})\s+/.test(lines[i]) &&
      !lines[i].trimStart().startsWith("> ") &&
      !/^\s*[-*+]\s+/.test(lines[i]) &&
      !/^\s*\d+\.\s+/.test(lines[i])
    ) {
      pLines.push(lines[i]);
      i++;
    }
    elements.push(
      <p key={`p_${blockKey++}`} className="text-[12px] text-zinc-800 leading-relaxed my-1 whitespace-pre-wrap break-words">
        {renderInlineMarkdown(pLines.join("\n"), `p_${blockKey}`)}
      </p>
    );
  }

  return <div className="space-y-0.5">{elements}</div>;
};

function summarizeInput(input: any): string {
  if (input === null || input === undefined) return "";
  if (typeof input === "string") return input.length > 90 ? `${input.slice(0, 90)}…` : input;
  try {
    const s = JSON.stringify(input);
    return s.length > 90 ? `${s.slice(0, 90)}…` : s;
  } catch {
    return String(input);
  }
}

const InterleavedTraceList: React.FC<{
  items: AgentTraceItem[];
  defaultExpandAll?: boolean;
  onCopy?: (t: string) => void;
}> = ({ items, defaultExpandAll = false, onCopy }) => {
  const [expanded, setExpanded] = useState<Record<number, boolean>>(() =>
    defaultExpandAll ? Object.fromEntries(items.map((_, i) => [i, true])) : {}
  );

  if (items.length === 0) {
    return (
      <div className="bg-white border border-dashed border-zinc-200 rounded-lg p-5 text-center text-[11px] text-zinc-400">
        本次运行未记录到思考过程或工具调用动作
      </div>
    );
  }

  let actionSeq = 0;

  return (
    <div className="relative pl-4 space-y-2 before:content-[''] before:absolute before:left-[7px] before:top-2 before:bottom-2 before:w-px before:bg-zinc-200">
      {items.map((item, idx) => {
        const open = Boolean(expanded[idx]);

        if (item.type === "thinking") {
          const text = String(item.text || "").trim();
          const firstLine = text.split("\n")[0] || "";
          const preview = firstLine.length > 72 ? `${firstLine.slice(0, 72)}…` : firstLine;
          return (
            <div key={`th_${idx}`} className="relative">
              <span className="absolute -left-[13px] top-2.5 w-2.5 h-2.5 rounded-full bg-amber-400 ring-2 ring-white" />
              <div className="rounded-lg border border-amber-200/80 bg-amber-50/40 overflow-hidden">
                <button
                  type="button"
                  onClick={() => setExpanded((prev) => ({ ...prev, [idx]: !prev[idx] }))}
                  className="w-full px-2.5 py-1.5 flex items-center justify-between gap-2 text-left hover:bg-amber-50/80 transition-colors"
                >
                  <div className="flex items-center gap-1.5 min-w-0">
                    <Brain className="w-3.5 h-3.5 text-amber-600 shrink-0" />
                    <span className="text-[11px] font-medium text-amber-900 shrink-0">思考</span>
                    {!open && preview && (
                      <span className="text-[10.5px] text-amber-700/80 truncate">{preview}</span>
                    )}
                  </div>
                  {open ? (
                    <ChevronDown className="w-3.5 h-3.5 text-amber-600 shrink-0" />
                  ) : (
                    <ChevronRight className="w-3.5 h-3.5 text-amber-600 shrink-0" />
                  )}
                </button>
                {open && (
                  <div className="px-3 py-2 border-t border-amber-200/60 bg-white/80">
                    <pre className="text-[11px] font-sans text-zinc-700 whitespace-pre-wrap break-words leading-relaxed">
                      {text}
                    </pre>
                  </div>
                )}
              </div>
            </div>
          );
        }

        if (item.type === "action" && item.action) {
          actionSeq += 1;
          const act = item.action;
          const summary = summarizeInput(act.input);
          return (
            <div key={act.id || `act_${idx}`} className="relative">
              <span
                className={`absolute -left-[13px] top-2.5 w-2.5 h-2.5 rounded-full ring-2 ring-white ${
                  act.status === "running"
                    ? "bg-emerald-500 animate-pulse"
                    : act.is_error
                      ? "bg-rose-500"
                      : "bg-violet-500"
                }`}
              />
              <div
                className={`rounded-lg border overflow-hidden bg-white ${
                  act.is_error ? "border-rose-200" : "border-zinc-200/80"
                }`}
              >
                <button
                  type="button"
                  onClick={() => setExpanded((prev) => ({ ...prev, [idx]: !prev[idx] }))}
                  className="w-full px-2.5 py-2 flex items-center justify-between gap-2 text-left hover:bg-zinc-50/80 transition-colors"
                >
                  <div className="flex items-center gap-2 min-w-0">
                    <span className="text-[10px] font-mono text-zinc-400 shrink-0">#{actionSeq}</span>
                    {act.is_error ? (
                      <AlertCircle className="w-3.5 h-3.5 text-rose-500 shrink-0" />
                    ) : (
                      <Wrench className="w-3.5 h-3.5 text-violet-500 shrink-0" />
                    )}
                    <code className="text-[11px] font-mono font-semibold text-zinc-900 shrink-0">
                      {act.tool}
                    </code>
                    {summary && (
                      <span className="text-[10.5px] font-mono text-zinc-500 truncate">{summary}</span>
                    )}
                  </div>
                  {open ? (
                    <ChevronDown className="w-3.5 h-3.5 text-zinc-400 shrink-0" />
                  ) : (
                    <ChevronRight className="w-3.5 h-3.5 text-zinc-400 shrink-0" />
                  )}
                </button>
                {open && (
                  <div className="px-3 py-2 border-t border-zinc-100 bg-zinc-50/40 space-y-2 text-[11px]">
                    {act.input !== undefined && act.input !== null && (
                      <div className="space-y-1">
                        <div className="flex items-center justify-between text-[10px] text-zinc-500 font-medium">
                          <span>输入参数</span>
                          <button
                            type="button"
                            onClick={() => {
                              const s =
                                typeof act.input === "string"
                                  ? act.input
                                  : JSON.stringify(act.input, null, 2);
                              navigator.clipboard?.writeText(s).catch(() => {});
                              onCopy?.(s);
                            }}
                            className="hover:text-zinc-800 inline-flex items-center gap-0.5"
                          >
                            <Copy className="w-2.5 h-2.5" />
                            复制
                          </button>
                        </div>
                        <pre className="p-2 rounded bg-white border border-zinc-200/80 font-mono text-[10.5px] text-zinc-700 overflow-x-auto max-h-48 leading-relaxed">
                          {typeof act.input === "string"
                            ? act.input
                            : JSON.stringify(act.input, null, 2)}
                        </pre>
                      </div>
                    )}
                    {act.output !== undefined && act.output !== "" && (
                      <div className="space-y-1">
                        <div className="text-[10px] text-zinc-500 font-medium">
                          {act.is_error ? "错误输出" : "返回结果"}
                        </div>
                        <pre
                          className={`p-2 rounded border font-mono text-[10.5px] overflow-x-auto max-h-56 whitespace-pre-wrap break-all leading-relaxed ${
                            act.is_error
                              ? "bg-rose-50 border-rose-200 text-rose-700"
                              : "bg-white border-zinc-200/80 text-zinc-700"
                          }`}
                        >
                          {act.output}
                        </pre>
                      </div>
                    )}
                  </div>
                )}
              </div>
            </div>
          );
        }

        // Intermediate text note
        const note = String(item.text || "").trim();
        if (!note) return null;
        return (
          <div key={`txt_${idx}`} className="relative">
            <span className="absolute -left-[13px] top-2.5 w-2.5 h-2.5 rounded-full bg-zinc-300 ring-2 ring-white" />
            <div className="rounded-lg border border-zinc-200/70 bg-white px-2.5 py-1.5 text-[11px] text-zinc-600 flex items-start gap-1.5">
              <MessageSquare className="w-3 h-3 text-zinc-400 shrink-0 mt-0.5" />
              <span className="whitespace-pre-wrap break-words leading-relaxed">{note}</span>
            </div>
          </div>
        );
      })}
    </div>
  );
};

export const AgentReplyView: React.FC<{
  data: AgentOutputData;
  onCopy?: (text: string) => void;
  onOpenActions?: () => void;
}> = ({ data, onCopy, onOpenActions }) => {
  const [traceOpen, setTraceOpen] = useState(false);
  const [dataOpen, setDataOpen] = useState(true);
  const [copiedSess, setCopiedSess] = useState(false);

  const traceItems = useMemo(() => buildTraceItems(data), [data]);
  const thinkingCount = traceItems.filter((x) => x.type === "thinking").length;
  const actionsCount = traceItems.filter((x) => x.type === "action").length;
  const usageEntries =
    data.usage && typeof data.usage === "object"
      ? Object.entries(data.usage)
          .filter(([, v]) => typeof v === "number" || typeof v === "string")
          .slice(0, 4)
      : [];

  return (
    <div className="space-y-2">
      {/* Top Meta Header */}
      <div className="flex items-center justify-between gap-2 flex-wrap px-2.5 py-1.5 rounded-lg bg-violet-50/60 border border-violet-200/70 text-[10.5px]">
        <div className="flex items-center gap-2 flex-wrap">
          <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-violet-600 text-white font-mono font-semibold text-[10px]">
            <Terminal className="w-2.5 h-2.5" />
            {data.harness}
          </span>
          {typeof data.duration_ms === "number" && (
            <span className="font-mono text-zinc-600">{(data.duration_ms / 1000).toFixed(2)}s</span>
          )}
          {usageEntries.map(([k, v]) => (
            <span key={k} className="font-mono text-zinc-500">
              {k}: <strong className="text-zinc-700">{String(v)}</strong>
            </span>
          ))}
        </div>
        <div className="flex items-center gap-1.5">
          {data.session_id && (
            <button
              type="button"
              title={`点击复制 session_id: ${data.session_id}`}
              onClick={() => {
                navigator.clipboard?.writeText(data.session_id || "").catch(() => {});
                setCopiedSess(true);
                setTimeout(() => setCopiedSess(false), 1200);
                onCopy?.(data.session_id || "");
              }}
              className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-white border border-zinc-200 text-zinc-600 hover:text-zinc-900 font-mono text-[10px]"
            >
              {copiedSess ? (
                <Check className="w-2.5 h-2.5 text-emerald-600" />
              ) : (
                <Copy className="w-2.5 h-2.5" />
              )}
              {data.session_id.slice(0, 10)}
            </button>
          )}
        </div>
      </div>

      {/* Collapsible Interleaved Thinking & Actions Summary */}
      {traceItems.length > 0 && (
        <div className="rounded-lg border border-zinc-200/80 bg-zinc-50/60 overflow-hidden">
          <div className="px-2.5 py-1.5 flex items-center justify-between gap-2 text-[11px]">
            <button
              type="button"
              onClick={() => setTraceOpen((v) => !v)}
              className="inline-flex items-center gap-1.5 font-medium text-zinc-700 hover:text-zinc-900"
            >
              {traceOpen ? <ChevronDown className="w-3.5 h-3.5" /> : <ChevronRight className="w-3.5 h-3.5" />}
              <Brain className="w-3.5 h-3.5 text-amber-600" />
              <span>
                执行过程：{thinkingCount > 0 ? `${thinkingCount} 段思考` : ""}
                {thinkingCount > 0 && actionsCount > 0 ? " · " : ""}
                {actionsCount > 0 ? `${actionsCount} 次动作` : ""}
              </span>
            </button>
            {onOpenActions && (
              <button
                type="button"
                onClick={onOpenActions}
                className="text-[10.5px] text-violet-600 hover:text-violet-800 hover:underline shrink-0"
              >
                在动作记录查看 ▸
              </button>
            )}
          </div>
          {traceOpen && (
            <div className="px-2.5 pb-2.5 pt-1 border-t border-zinc-200/70 max-h-72 overflow-y-auto">
              <InterleavedTraceList items={traceItems} onCopy={onCopy} />
            </div>
          )}
        </div>
      )}

      {/* Markdown Reply Body */}
      <div className="bg-white border border-zinc-200/80 rounded-lg px-3 py-2.5">
        {data.text && data.text.trim() ? (
          <MarkdownView content={data.text} onCopy={onCopy} />
        ) : (
          <div className="text-[11px] text-zinc-400 italic">（无文本回复）</div>
        )}
      </div>

      {/* Structured JSON data block */}
      {data.data !== null && data.data !== undefined && (
        <div className="rounded-lg border border-indigo-200/80 bg-white overflow-hidden">
          <button
            type="button"
            onClick={() => setDataOpen((v) => !v)}
            className="w-full px-2.5 py-1.5 bg-indigo-50/50 flex items-center justify-between text-[11px] font-medium text-indigo-800"
          >
            <span>提取的结构化 JSON (data)</span>
            {dataOpen ? <ChevronDown className="w-3.5 h-3.5" /> : <ChevronRight className="w-3.5 h-3.5" />}
          </button>
          {dataOpen && (
            <pre className="p-2.5 text-[11px] font-mono text-zinc-700 overflow-x-auto leading-relaxed">
              {JSON.stringify(data.data, null, 2)}
            </pre>
          )}
        </div>
      )}
    </div>
  );
};

export const AgentActionsView: React.FC<{
  data: AgentOutputData;
  onCopy?: (text: string) => void;
}> = ({ data, onCopy }) => {
  const [modalOpen, setModalOpen] = useState(false);
  const traceItems = useMemo(() => buildTraceItems(data), [data]);
  const thinkingCount = traceItems.filter((x) => x.type === "thinking").length;
  const actionsCount = traceItems.filter((x) => x.type === "action").length;

  useEffect(() => {
    if (!modalOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setModalOpen(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [modalOpen]);

  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between px-1">
        <div className="text-[11px] text-zinc-500">
          时序轨迹 · <strong className="text-zinc-800">{thinkingCount}</strong> 段思考 ·{" "}
          <strong className="text-zinc-800">{actionsCount}</strong> 次动作
          {data.harness ? ` · ${data.harness}` : ""}
        </div>
        {traceItems.length > 0 && (
          <button
            type="button"
            onClick={() => setModalOpen(true)}
            className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-white border border-zinc-200 text-[10.5px] text-zinc-600 hover:text-indigo-700 hover:border-indigo-200"
          >
            <Maximize2 className="w-3 h-3" />
            独立窗口查看
          </button>
        )}
      </div>

      <InterleavedTraceList items={traceItems} onCopy={onCopy} />

      {modalOpen &&
        createPortal(
          <div
            className="fixed inset-0 z-50 bg-zinc-900/45 backdrop-blur-[1px] flex items-center justify-center p-6"
            onClick={() => setModalOpen(false)}
          >
            <div
              className="w-full max-w-4xl max-h-[84vh] bg-zinc-50 rounded-2xl shadow-2xl border border-zinc-200 flex flex-col overflow-hidden"
              onClick={(e) => e.stopPropagation()}
            >
              <div className="px-5 py-3 bg-white border-b border-zinc-200 flex items-center justify-between gap-3">
                <div className="flex items-center gap-2 min-w-0">
                  <Wrench className="w-4 h-4 text-violet-600 shrink-0" />
                  <span className="text-sm font-semibold text-zinc-900">
                    思考与动作轨迹 ({thinkingCount} 思考 · {actionsCount} 动作)
                  </span>
                  <span className="px-1.5 py-0.5 rounded bg-violet-50 text-violet-700 font-mono text-[10.5px]">
                    {data.harness}
                  </span>
                </div>
                <button
                  type="button"
                  onClick={() => setModalOpen(false)}
                  title="关闭 (Esc)"
                  className="p-1.5 rounded-md text-zinc-500 hover:text-zinc-900 hover:bg-zinc-100"
                >
                  <X className="w-4 h-4" />
                </button>
              </div>
              <div className="flex-1 overflow-y-auto p-4">
                <InterleavedTraceList items={traceItems} defaultExpandAll onCopy={onCopy} />
              </div>
            </div>
          </div>,
          document.body
        )}
    </div>
  );
};
