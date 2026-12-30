import React, { useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import {
  AlertCircle,
  Brain,
  Check,
  ChevronDown,
  ChevronRight,
  Copy,
  Database,
  FileText,
  Loader2,
  Maximize2,
  MessageSquare,
  Pin,
  PinOff,
  RotateCcw,
  Send,
  ShieldCheck,
  Sparkles,
  Terminal,
  User,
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
  turns?: number;
  stop_reason?: string;
  hooks_log?: Array<Record<string, any>>;
  system_prompt?: string;
  model?: string;
  context?: {
    messages?: Array<Record<string, any>>;
    system?: Array<Record<string, any>>;
    meta?: Record<string, any>;
  };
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
  const regex = /(`[^`]+`|\*\*[^*]+\*\*|\[[^\]]+\]\(https?:\/\/[^)]+\)|(?<!\*)\*(?!\s)(?:[^*]+?)(?<!\s)\*(?!\*))/g;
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
          {renderInlineMarkdown(token.slice(2, -2), `${keyPrefix}_bi_${idx}`)}
        </strong>
      );
    } else if (token.startsWith("*") && token.endsWith("*") && token.length > 2) {
      nodes.push(
        <em key={`${keyPrefix}_i_${idx++}`} className="italic text-zinc-800">
          {renderInlineMarkdown(token.slice(1, -1), `${keyPrefix}_ii_${idx}`)}
        </em>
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

function splitTableRow(row: string): string[] {
  const trimmed = row.trim().replace(/^\|/, "").replace(/\|$/, "");
  return trimmed.split("|").map((c) => c.trim());
}

function isTableSeparator(row: string): boolean {
  const cells = splitTableRow(row);
  return cells.length > 0 && cells.every((c) => /^:?-{2,}:?$/.test(c));
}

function isTableStart(lines: string[], idx: number): boolean {
  if (idx + 1 >= lines.length) return false;
  const header = lines[idx].trim();
  const sep = lines[idx + 1].trim();
  return header.includes("|") && sep.includes("|") && isTableSeparator(sep);
}

export const MarkdownView: React.FC<{ content: string; onCopy?: (t: string) => void }> = ({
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
          <div className="flex items-center justify-between px-2.5 py-1 bg-zinc-800/90 text-[10px] text-zinc-400 select-none">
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

    if (/^\s*(?:-{3,}|\*{3,}|_{3,})\s*$/.test(line)) {
      elements.push(<hr key={`hr_${blockKey++}`} className="my-2 border-zinc-200" />);
      i++;
      continue;
    }

    if (isTableStart(lines, i)) {
      const headers = splitTableRow(lines[i]);
      i += 2;
      const bodyRows: string[][] = [];
      while (i < lines.length && lines[i].trim() && lines[i].includes("|")) {
        bodyRows.push(splitTableRow(lines[i]));
        i++;
      }
      const tKey = blockKey++;
      elements.push(
        <div key={`tbl_${tKey}`} className="my-2 overflow-x-auto rounded-lg border border-zinc-200">
          <table className="min-w-full border-collapse text-[11.5px] text-left">
            <thead className="bg-zinc-50 text-zinc-700">
              <tr>
                {headers.map((h, hi) => (
                  <th
                    key={hi}
                    className="px-2.5 py-1.5 font-semibold border-b border-zinc-200 whitespace-nowrap"
                  >
                    {renderInlineMarkdown(h, `th_${tKey}_${hi}`)}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-100 bg-white">
              {bodyRows.map((row, ri) => (
                <tr key={ri} className="hover:bg-zinc-50/70">
                  {headers.map((_, ci) => (
                    <td key={ci} className="px-2.5 py-1.5 text-zinc-700 align-top">
                      {renderInlineMarkdown(row[ci] ?? "", `td_${tKey}_${ri}_${ci}`)}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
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
      !/^\s*\d+\.\s+/.test(lines[i]) &&
      !/^\s*(?:-{3,}|\*{3,}|_{3,})\s*$/.test(lines[i]) &&
      !isTableStart(lines, i)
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

const STOP_REASON_LABELS: Record<string, { label: string; cls: string }> = {
  end_turn: { label: "正常完成", cls: "bg-emerald-50 text-emerald-700 border-emerald-200" },
  completed: { label: "正常完成", cls: "bg-emerald-50 text-emerald-700 border-emerald-200" },
  max_turns: { label: "达到轮数上限", cls: "bg-amber-50 text-amber-700 border-amber-200" },
  budget_exceeded: { label: "超出预算", cls: "bg-rose-50 text-rose-700 border-rose-200" },
  cancelled: { label: "已取消", cls: "bg-zinc-100 text-zinc-600 border-zinc-200" },
  tool_calls: { label: "等待下轮", cls: "bg-indigo-50 text-indigo-700 border-indigo-200" },
};

function formatBytes(n: number): string {
  if (!Number.isFinite(n) || n < 0) return "0 B";
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / (1024 * 1024)).toFixed(2)} MB`;
}

export function isContextOutput(val: any): boolean {
  return Boolean(
    val &&
      typeof val === "object" &&
      !Array.isArray(val) &&
      typeof val.session_id === "string" &&
      val.context &&
      typeof val.context === "object" &&
      typeof val.messages_count === "number"
  );
}

export function isWorkspaceFileOutput(val: any): boolean {
  return Boolean(
    val &&
      typeof val === "object" &&
      !Array.isArray(val) &&
      typeof val.output_dir === "string" &&
      typeof val.path === "string" &&
      typeof val.abs_path === "string" &&
      typeof val.bytes === "number"
  );
}

export const HarnessContextOutputView: React.FC<{
  data: Record<string, any>;
  onCopy?: (text: string) => void;
}> = ({ data, onCopy }) => {
  const [copiedId, setCopiedId] = useState(false);
  const [copiedPath, setCopiedPath] = useState(false);
  const sid = String(data.session_id || "");
  const sessionFile = String(data.session_file || "");
  const compacted = Boolean(data.compacted || data.compaction?.compacted);
  const usage = (data.usage || data.context?.meta?.usage || {}) as Record<string, any>;
  const usageIn = Number(usage.input_tokens ?? usage.prompt_tokens ?? 0);
  const usageOut = Number(usage.output_tokens ?? usage.completion_tokens ?? 0);
  const usageTotal = Number(
    usage.total_tokens ?? usageIn + usageOut
  );
  const turns = Number(data.turns ?? data.context?.meta?.turns ?? 0);

  return (
    <div className="space-y-2">
      <div className="rounded-lg border border-violet-200/80 bg-violet-50/40 p-2.5 space-y-2">
        <div className="flex items-center justify-between gap-2 flex-wrap">
          <div className="flex items-center gap-1.5 min-w-0">
            <Database className="w-3.5 h-3.5 text-violet-600 shrink-0" />
            <span className="text-[11px] font-semibold text-violet-950 whitespace-nowrap">会话上下文</span>
            <span
              className={`px-1.5 py-0.5 rounded text-[10px] font-medium whitespace-nowrap ${
                data.loaded_from_disk
                  ? "bg-emerald-50 text-emerald-700 border border-emerald-200"
                  : "bg-white text-zinc-600 border border-zinc-200"
              }`}
            >
              {data.loaded_from_disk ? "已从磁盘恢复" : "新会话"}
            </span>
            {compacted && (
              <span className="px-1.5 py-0.5 rounded bg-amber-50 text-amber-700 border border-amber-200 text-[10px] font-medium whitespace-nowrap">
                已安全压缩
              </span>
            )}
          </div>
          {sid && (
            <button
              type="button"
              title={`点击复制 session_id: ${sid}`}
              onClick={() => {
                navigator.clipboard?.writeText(sid).catch(() => {});
                setCopiedId(true);
                setTimeout(() => setCopiedId(false), 1200);
                onCopy?.(sid);
              }}
              className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-white border border-zinc-200 text-zinc-700 hover:text-zinc-900 font-mono text-[10px] max-w-[200px]"
            >
              {copiedId ? <Check className="w-2.5 h-2.5 text-emerald-600 shrink-0" /> : <Copy className="w-2.5 h-2.5 shrink-0" />}
              <span className="truncate">{sid}</span>
            </button>
          )}
        </div>

        <div className="grid grid-cols-3 gap-2">
          <div
            className="rounded-md bg-white border border-zinc-200/80 px-2.5 py-1.5"
            title="上下文 messages 数组的条数：包含用户消息、助手回复（可能含 tool_calls）与工具返回消息，不等同于对话轮数；system 提示词不计入此数字"
          >
            <div className="text-[10px] text-zinc-400">消息条数</div>
            <div className="text-sm font-mono font-semibold text-zinc-800">{data.messages_count ?? 0}</div>
          </div>
          <div
            className="rounded-md bg-white border border-zinc-200/80 px-2.5 py-1.5"
            title="本地按字符粗略估算的当前上下文 Token（ASCII 约 4 字符/token，非 ASCII 约 1.5 token/字符），用于自动压缩阈值，不等于模型 API 实际计费 Token"
          >
            <div className="text-[10px] text-zinc-400">估算 Token</div>
            <div className="text-sm font-mono font-semibold text-violet-700">{data.estimated_tokens ?? 0}</div>
          </div>
          <div
            className="rounded-md bg-white border border-zinc-200/80 px-2.5 py-1.5"
            title="挂在 harness.context 自身 cap 端口上的共享工具数（不含下游 Agent 自己挂载的工具）"
          >
            <div className="text-[10px] text-zinc-400">共享工具</div>
            <div className="text-sm font-mono font-semibold text-zinc-800">{data.tools_count ?? 0}</div>
          </div>
        </div>

        {(turns > 0 || usageTotal > 0) && (
          <div
            className="flex items-center justify-between gap-2 px-2 py-1 rounded bg-white/90 border border-violet-200/70 text-[10.5px] text-zinc-600"
            title="实际 Token 来自模型 API 每次响应的 usage 累加（含多轮请求重复发送的上下文）；轮次为模型调用轮数"
          >
            <span>模型轮次 {turns}</span>
            <span className="font-mono">
              实际 Token（API 累计）：↑{usageIn} ↓{usageOut} · 总 {usageTotal}
            </span>
          </div>
        )}

        {sessionFile && (
          <div className="flex items-center justify-between gap-2 px-2 py-1 rounded bg-white/90 border border-zinc-200/70 text-[10.5px]">
            <span className="font-mono text-zinc-600 truncate" title={sessionFile}>
              {sessionFile}
            </span>
            <button
              type="button"
              onClick={() => {
                navigator.clipboard?.writeText(sessionFile).catch(() => {});
                setCopiedPath(true);
                setTimeout(() => setCopiedPath(false), 1200);
                onCopy?.(sessionFile);
              }}
              className="inline-flex items-center gap-1 text-[10px] text-zinc-500 hover:text-zinc-800 shrink-0 whitespace-nowrap"
            >
              {copiedPath ? <Check className="w-2.5 h-2.5 text-emerald-600" /> : <Copy className="w-2.5 h-2.5" />}
              {copiedPath ? "已复制" : "复制路径"}
            </button>
          </div>
        )}
      </div>
    </div>
  );
};

export const WorkspaceFileOutputView: React.FC<{
  data: Record<string, any>;
  onCopy?: (text: string) => void;
}> = ({ data, onCopy }) => {
  const [copied, setCopied] = useState(false);
  const absPath = String(data.abs_path || "");
  const relPath = String(data.path || "");
  const outDir = String(data.output_dir || "");
  const bytes = Number(data.bytes || 0);
  const isAppend = Boolean(data.append);

  return (
    <div className="rounded-lg border border-emerald-200/80 bg-emerald-50/35 p-3 space-y-2">
      <div className="flex items-center justify-between gap-2 flex-wrap">
        <div className="flex items-center gap-1.5 min-w-0">
          <FileText className="w-4 h-4 text-emerald-600 shrink-0" />
          <span className="text-xs font-semibold text-emerald-950 truncate">{relPath}</span>
          <span className="px-1.5 py-0.5 rounded bg-white border border-emerald-200 text-emerald-700 font-mono text-[10px] whitespace-nowrap">
            {formatBytes(bytes)}
          </span>
          <span className="px-1.5 py-0.5 rounded bg-zinc-100 text-zinc-600 text-[10px] whitespace-nowrap">
            {isAppend ? "追加写入" : "覆盖写入"}
          </span>
        </div>
        <button
          type="button"
          onClick={() => {
            navigator.clipboard?.writeText(absPath).catch(() => {});
            setCopied(true);
            setTimeout(() => setCopied(false), 1200);
            onCopy?.(absPath);
          }}
          className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-white border border-zinc-200 text-[10.5px] text-zinc-600 hover:text-zinc-900 whitespace-nowrap"
        >
          {copied ? <Check className="w-3 h-3 text-emerald-600" /> : <Copy className="w-3 h-3" />}
          {copied ? "已复制路径" : "复制完整路径"}
        </button>
      </div>
      <div className="space-y-1 text-[10.5px] font-mono text-zinc-600 bg-white/90 rounded-md border border-zinc-200/70 px-2.5 py-1.5">
        <div className="truncate" title={outDir}>
          <span className="text-zinc-400">目录: </span>
          {outDir}
        </div>
        <div className="truncate" title={absPath}>
          <span className="text-zinc-400">文件: </span>
          {absPath}
        </div>
      </div>
    </div>
  );
};

export const LiveWorkingBanner: React.FC<{ label?: string }> = ({ label }) => (
  <div className="rounded-lg border border-violet-200/90 bg-gradient-to-r from-violet-50/90 via-indigo-50/70 to-violet-50/90 px-3 py-2.5 flex items-center gap-2.5">
    <div className="relative flex items-center justify-center shrink-0">
      <Loader2 className="w-4 h-4 text-violet-600 animate-spin" />
    </div>
    <div className="min-w-0 flex-1 space-y-1">
      <div className="flex items-center gap-1.5 text-[11.5px] font-medium text-violet-900">
        <span>{label || "Agent 正在思考与执行中..."}</span>
        <span className="inline-flex gap-0.5 items-center">
          <span className="w-1 h-1 rounded-full bg-violet-500 animate-bounce [animation-delay:-0.2s]" />
          <span className="w-1 h-1 rounded-full bg-violet-500 animate-bounce [animation-delay:-0.1s]" />
          <span className="w-1 h-1 rounded-full bg-violet-500 animate-bounce" />
        </span>
      </div>
      <div className="h-1.5 w-full rounded-full bg-violet-100 overflow-hidden">
        <div className="h-full w-1/2 rounded-full bg-gradient-to-r from-violet-400 via-indigo-500 to-violet-400 animate-pulse" />
      </div>
    </div>
  </div>
);

export const AgentWorkbenchModal: React.FC<{
  open: boolean;
  onClose: () => void;
  nodeLabel?: string;
  templatePrompt?: string;
  systemPrompt?: string;
  data?: AgentOutputData | null;
  isRunning?: boolean;
  onSendFollowUp?: (text: string) => void;
  onResetSession?: () => void;
  onCopy?: (text: string) => void;
}> = ({
  open,
  onClose,
  nodeLabel,
  templatePrompt,
  systemPrompt,
  data,
  isRunning,
  onSendFollowUp,
  onResetSession,
  onCopy,
}) => {
  const [draft, setDraft] = useState("");
  const [pendingUserMsg, setPendingUserMsg] = useState("");
  const [copiedReply, setCopiedReply] = useState(false);
  const scrollRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  const activeStreaming = Boolean(isRunning || data?.streaming);

  useEffect(() => {
    if (!activeStreaming) {
      setPendingUserMsg("");
    }
  }, [activeStreaming]);

  const traceItems = useMemo(() => (data ? buildTraceItems(data) : []), [data]);
  const hooksLog = Array.isArray(data?.hooks_log) ? data!.hooks_log! : [];
  const contextMessages = useMemo(() => {
    const msgs = data?.context?.messages;
    return Array.isArray(msgs) ? msgs : [];
  }, [data]);

  useEffect(() => {
    if (!open) return;
    const el = scrollRef.current;
    if (el) {
      el.scrollTop = el.scrollHeight;
    }
  }, [open, contextMessages.length, traceItems.length, data?.text, pendingUserMsg, activeStreaming]);

  if (!open) return null;

  const usage = data?.usage && typeof data.usage === "object" ? data.usage : null;
  const inTok = usage ? Number(usage.input_tokens ?? usage.prompt_tokens ?? 0) : 0;
  const outTok = usage ? Number(usage.output_tokens ?? usage.completion_tokens ?? 0) : 0;
  const cachedTok = usage ? Number(usage.cached_tokens ?? 0) : 0;
  const cacheHitPct = inTok > 0 && cachedTok > 0 ? Math.min(100, Math.round((cachedTok / inTok) * 100)) : 0;
  const totalTok = usage ? Number(usage.total_tokens ?? (inTok + outTok)) : 0;
  const compactions = Number(data?.context?.meta?.compactions ?? 0);
  const hasUsage = Boolean(usage && (inTok > 0 || outTok > 0 || totalTok > 0));
  const effSystem = (data?.system_prompt || systemPrompt || "").trim();
  const hasSessionContext = Boolean(data?.context && typeof data.context === "object");

  // Split context.messages into earlier chronological history + latest real user turn
  // Internal "[系统提示]" nudges and "[历史对话压缩摘要]" are NOT real user prompts.
  const isSystemNoticeMsg = (m: any): boolean =>
    Boolean(m && m.role === "user" && /^\s*\[系统提示\]/.test(String(m.content || "")));
  const isCompactionSummaryMsg = (m: any): boolean =>
    Boolean(m && m.role === "user" && /^\s*\[历史对话压缩摘要\]/.test(String(m.content || "")));

  let lastUserIdx = -1;
  if (!pendingUserMsg) {
    for (let i = contextMessages.length - 1; i >= 0; i--) {
      const m = contextMessages[i];
      if (
        m &&
        m.role === "user" &&
        String(m.content || "").trim() &&
        !isSystemNoticeMsg(m) &&
        !isCompactionSummaryMsg(m)
      ) {
        lastUserIdx = i;
        break;
      }
    }
  }
  const historySlice = pendingUserMsg
    ? contextMessages
    : lastUserIdx > 0
      ? contextMessages.slice(0, lastUserIdx)
      : [];

  type TimelineEntry =
    | { kind: "user"; content: string }
    | { kind: "notice"; content: string }
    | { kind: "compaction"; content: string }
    | { kind: "assistant"; content: string }
    | { kind: "tool_group"; rounds: number; calls: Array<{ name: string; args: string; result?: string }> };

  const buildTimelineEntries = (slice: any[]): TimelineEntry[] => {
    const out: TimelineEntry[] = [];
    let pendingGroup: { kind: "tool_group"; rounds: number; calls: Array<{ name: string; args: string; result?: string }> } | null = null;
    const callById = new Map<string, { name: string; args: string; result?: string }>();
    const flushGroup = () => {
      if (pendingGroup && pendingGroup.calls.length > 0) {
        out.push(pendingGroup);
      }
      pendingGroup = null;
      callById.clear();
    };
    for (const m of slice) {
      if (!m || typeof m !== "object") continue;
      const role = String(m.role || "");
      const txt = String(m.content ?? "").trim();
      if (role === "user") {
        if (!txt) continue;
        flushGroup();
        if (isCompactionSummaryMsg(m)) {
          out.push({ kind: "compaction", content: txt });
        } else if (isSystemNoticeMsg(m)) {
          out.push({ kind: "notice", content: txt });
        } else {
          out.push({ kind: "user", content: txt });
        }
      } else if (role === "assistant") {
        const tcs = Array.isArray(m.tool_calls) ? m.tool_calls : [];
        if (txt) {
          flushGroup();
          out.push({ kind: "assistant", content: txt });
        }
        if (tcs.length > 0) {
          if (!pendingGroup) pendingGroup = { kind: "tool_group", rounds: 0, calls: [] };
          pendingGroup.rounds += 1;
          for (const tc of tcs) {
            const name = String(tc?.name || tc?.function?.name || "tool");
            const rawArgs = tc?.arguments ?? tc?.function?.arguments ?? {};
            const argsStr = typeof rawArgs === "string" ? rawArgs : JSON.stringify(rawArgs);
            const item = { name, args: argsStr };
            pendingGroup.calls.push(item);
            if (tc?.id) callById.set(String(tc.id), item);
          }
        }
      } else if (role === "tool") {
        const tid = m.tool_call_id ? String(m.tool_call_id) : "";
        const target = (tid && callById.get(tid)) || null;
        if (target) {
          target.result = txt.length > 800 ? `${txt.slice(0, 800)}…` : txt;
        } else {
          if (!pendingGroup) pendingGroup = { kind: "tool_group", rounds: 0, calls: [] };
          pendingGroup.calls.push({
            name: String(m.name || "tool"),
            args: "",
            result: txt.length > 800 ? `${txt.slice(0, 800)}…` : txt,
          });
        }
      }
    }
    flushGroup();
    return out;
  };

  const historyEntries = buildTimelineEntries(historySlice);
  const currentTurnSlice =
    !pendingUserMsg && lastUserIdx >= 0 ? contextMessages.slice(lastUserIdx + 1) : [];
  // When viewing a persisted session (traceItems is empty), reconstruct tool calls & system notices
  // between the user prompt and the final assistant reply so turns never silently disappear.
  const currentTurnEntries =
    traceItems.length === 0 && currentTurnSlice.length > 0
      ? buildTimelineEntries(currentTurnSlice.slice(0, Math.max(0, currentTurnSlice.length - (data?.text ? 1 : 0))))
      : [];

  const currentTurnUser = pendingUserMsg
    ? pendingUserMsg
    : lastUserIdx >= 0
      ? String(contextMessages[lastUserIdx]?.content || "").trim()
      : templatePrompt?.trim() || "";

  const handleSend = () => {
    const text = draft.trim();
    if (!text || !onSendFollowUp) return;
    setPendingUserMsg(text);
    onSendFollowUp(text);
    setDraft(""); // 交互式对话输入发送后自动清空，不修改画布节点模板
  };

  return createPortal(
    <div
      className="fixed inset-0 z-50 bg-zinc-900/50 backdrop-blur-[2px] flex items-center justify-center p-5"
      onClick={onClose}
    >
      <div
        className="w-full max-w-5xl h-[88vh] bg-zinc-50 rounded-2xl shadow-2xl border border-zinc-200 flex flex-col overflow-hidden"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Top Workbench Header */}
        <div className="px-4 py-2.5 bg-white border-b border-zinc-200 flex items-center justify-between gap-2 shrink-0">
          <div className="flex items-center gap-2 min-w-0 flex-wrap">
            <Sparkles className="w-4 h-4 text-violet-600 shrink-0" />
            <span className="text-sm font-semibold text-zinc-900 truncate">
              {nodeLabel || "Agent 对话工作台"}
            </span>
            {data?.harness && (
              <span className="px-2 py-0.5 rounded bg-violet-600 text-white font-mono text-[10.5px] font-medium whitespace-nowrap">
                {data.harness}
              </span>
            )}
            {typeof data?.turns === "number" && data.turns > 0 && (
              <span className="px-1.5 py-0.5 rounded bg-violet-50 border border-violet-200 text-violet-700 font-mono text-[10.5px] whitespace-nowrap">
                {data.turns} 轮
              </span>
            )}
            {contextMessages.length > 0 && (
              <span
                className="px-1.5 py-0.5 rounded bg-zinc-100 border border-zinc-200 text-zinc-600 font-mono text-[10.5px] whitespace-nowrap"
                title="当前会话上下文中已保存的消息条数（含历史对话）"
              >
                上下文 {contextMessages.length} 条
              </span>
            )}
            {hasUsage && (
              <span className="px-2 py-0.5 rounded bg-zinc-100 text-zinc-600 font-mono text-[10.5px] whitespace-nowrap">
                ↑{inTok} ↓{outTok} · {totalTok} tok
              </span>
            )}
            {cacheHitPct > 0 && (
              <span
                title={`Prompt 缓存命中 ${cachedTok} / ${inTok} tokens`}
                className="px-1.5 py-0.5 rounded bg-emerald-50 border border-emerald-200/80 text-emerald-700 font-mono text-[10.5px] whitespace-nowrap"
              >
                缓存 {cacheHitPct}%
              </span>
            )}
            {compactions > 0 && (
              <span
                title="长对话已自动触发安全压缩以保护上下文窗口"
                className="px-1.5 py-0.5 rounded bg-amber-50 border border-amber-200/80 text-amber-800 text-[10.5px] font-medium whitespace-nowrap"
              >
                已压缩 {compactions} 次
              </span>
            )}
            {activeStreaming && (
              <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-blue-50 border border-blue-200 text-blue-700 text-[10.5px] font-medium whitespace-nowrap">
                <Loader2 className="w-3 h-3 animate-spin" />
                正在工作
              </span>
            )}
          </div>
          <div className="flex items-center gap-1.5 shrink-0">
            {onResetSession && (data || pendingUserMsg) && (
              <button
                type="button"
                disabled={activeStreaming}
                onClick={() => {
                  setPendingUserMsg("");
                  setDraft("");
                  onResetSession();
                }}
                title="清空当前对话并新开独立会话（不修改画布节点模板）"
                className="inline-flex items-center gap-1 px-2 py-1 rounded-md bg-white border border-zinc-200 text-[11px] text-zinc-700 hover:bg-zinc-100 disabled:opacity-45 whitespace-nowrap"
              >
                <RotateCcw className="w-3 h-3" />
                新会话
              </button>
            )}
            {data?.text && data.text.trim() && (
              <button
                type="button"
                onClick={() => {
                  navigator.clipboard?.writeText(data.text || "").catch(() => {});
                  setCopiedReply(true);
                  setTimeout(() => setCopiedReply(false), 1200);
                  onCopy?.(data.text || "");
                }}
                className="inline-flex items-center gap-1 px-2 py-1 rounded-md bg-white border border-zinc-200 text-[11px] text-zinc-700 hover:bg-zinc-100 whitespace-nowrap"
              >
                {copiedReply ? <Check className="w-3 h-3 text-emerald-600" /> : <Copy className="w-3 h-3" />}
                {copiedReply ? "已复制" : "复制回复"}
              </button>
            )}
            <button
              type="button"
              onClick={onClose}
              title="关闭 (Esc)"
              className="p-1.5 rounded-md text-zinc-500 hover:text-zinc-900 hover:bg-zinc-100"
            >
              <X className="w-4 h-4" />
            </button>
          </div>
        </div>

        {/* Full Conversation Stream: System -> Earlier Turns -> Current User -> Thinking & Tool Calls & Hooks -> Assistant Reply */}
        <div ref={scrollRef} className="flex-1 overflow-y-auto px-5 py-4 space-y-4">
          {effSystem && (
            <div className="rounded-xl border border-zinc-200/80 bg-white/80 px-4 py-2.5 text-[11.5px] text-zinc-600">
              <div className="text-[10px] font-semibold uppercase tracking-wider text-zinc-400 mb-1">
                System 角色规则（仅当前节点生效）
              </div>
              <div className="whitespace-pre-wrap leading-relaxed">{effSystem}</div>
            </div>
          )}

          {/* Earlier conversation history (multi-turn chronological) */}
          {historyEntries.map((entry, idx) =>
            entry.kind === "user" ? (
              <div key={`hist_u_${idx}`} className="flex items-start gap-2.5 justify-end">
                <div className="max-w-[82%] rounded-2xl rounded-tr-sm bg-zinc-800/90 text-white px-4 py-2.5 text-[12.5px] leading-relaxed whitespace-pre-wrap shadow-xs">
                  {entry.content}
                </div>
                <div className="w-7 h-7 rounded-full bg-zinc-200 flex items-center justify-center shrink-0 mt-0.5">
                  <User className="w-3.5 h-3.5 text-zinc-600" />
                </div>
              </div>
            ) : entry.kind === "compaction" ? (
              <details
                key={`hist_cmp_${idx}`}
                className="rounded-xl border border-amber-200/80 bg-amber-50/50 px-3 py-2 text-[11.5px] text-amber-900"
              >
                <summary className="cursor-pointer select-none font-medium text-[11px] flex items-center gap-1.5">
                  <Database className="w-3 h-3 text-amber-600 shrink-0" />
                  历史对话压缩摘要 · 点击展开查看保留内容
                </summary>
                <div className="mt-2 pt-2 border-t border-amber-200/70 whitespace-pre-wrap leading-relaxed text-[11px] text-zinc-700">
                  {entry.content.replace(/^\s*\[历史对话压缩摘要\]\s*/, "")}
                </div>
              </details>
            ) : entry.kind === "notice" ? (
              <div key={`hist_n_${idx}`} className="flex justify-center">
                <div className="max-w-[90%] rounded-full border border-amber-200 bg-amber-50 px-3 py-1 text-[11px] text-amber-800">
                  {entry.content}
                </div>
              </div>
            ) : entry.kind === "tool_group" ? (
              <details
                key={`hist_t_${idx}`}
                className="group ml-9 rounded-xl border border-zinc-200/90 bg-white/90 px-3 py-2 text-[11.5px] text-zinc-600"
              >
                <summary className="cursor-pointer select-none flex items-center gap-1.5 text-[11px] font-medium text-zinc-600">
                  <Wrench className="w-3 h-3 text-violet-500 shrink-0" />
                  已执行 {entry.rounds || 1} 轮工具调用（{entry.calls.length} 次动作）·{" "}
                  <span className="group-open:hidden">点击展开明细</span>
                  <span className="hidden group-open:inline">点击收起明细</span>
                </summary>
                <div className="mt-2 space-y-1.5 max-h-72 overflow-y-auto pr-1">
                  {entry.calls.map((c, ci) => (
                    <div key={ci} className="rounded-lg bg-zinc-50 border border-zinc-100 px-2.5 py-1.5 font-mono text-[10.5px]">
                      <div className="font-semibold text-indigo-700">{c.name}</div>
                      {c.args && <div className="text-zinc-500 break-all mt-0.5">{c.args.length > 240 ? `${c.args.slice(0, 240)}…` : c.args}</div>}
                      {c.result && <div className="text-zinc-600 whitespace-pre-wrap break-all mt-1 pt-1 border-t border-zinc-200/70">{c.result}</div>}
                    </div>
                  ))}
                </div>
              </details>
            ) : (
              <div key={`hist_a_${idx}`} className="flex items-start gap-2.5">
                <div className="w-7 h-7 rounded-full bg-violet-100 text-violet-700 flex items-center justify-center shrink-0 mt-0.5">
                  <Sparkles className="w-3.5 h-3.5" />
                </div>
                <div className="flex-1 min-w-0 rounded-2xl rounded-tl-sm bg-white/90 border border-zinc-200/80 px-4 py-3 shadow-xs">
                  <MarkdownView content={entry.content} onCopy={onCopy} />
                </div>
              </div>
            )
          )}

          {/* Current turn user prompt */}
          {currentTurnUser && (
            <div className="flex items-start gap-2.5 justify-end">
              <div className="max-w-[82%] rounded-2xl rounded-tr-sm bg-zinc-900 text-white px-4 py-2.5 text-[12.5px] leading-relaxed whitespace-pre-wrap shadow-xs">
                {currentTurnUser}
              </div>
              <div className="w-7 h-7 rounded-full bg-zinc-200 flex items-center justify-center shrink-0 mt-0.5">
                <User className="w-3.5 h-3.5 text-zinc-600" />
              </div>
            </div>
          )}

          {/* Reconstructed tool timeline & system notices when viewing a loaded session */}
          {currentTurnEntries.length > 0 && (
            <div className="space-y-2.5">
              {currentTurnEntries.map((entry, idx) =>
                entry.kind === "notice" ? (
                  <div key={`cur_n_${idx}`} className="flex justify-center">
                    <div className="max-w-[90%] rounded-full border border-amber-200 bg-amber-50 px-3 py-1 text-[11px] text-amber-800">
                      {entry.content}
                    </div>
                  </div>
                ) : entry.kind === "tool_group" ? (
                  <details
                    key={`cur_t_${idx}`}
                    className="group ml-9 rounded-xl border border-zinc-200/90 bg-white/90 px-3 py-2 text-[11.5px] text-zinc-600"
                  >
                    <summary className="cursor-pointer select-none flex items-center gap-1.5 text-[11px] font-medium text-zinc-600">
                      <Wrench className="w-3 h-3 text-violet-500 shrink-0" />
                      已执行 {entry.rounds || 1} 轮工具调用（{entry.calls.length} 次动作）·{" "}
                      <span className="group-open:hidden">点击展开明细</span>
                      <span className="hidden group-open:inline">点击收起明细</span>
                    </summary>
                    <div className="mt-2 space-y-1.5 max-h-72 overflow-y-auto pr-1">
                      {entry.calls.map((c, ci) => (
                        <div key={ci} className="rounded-lg bg-zinc-50 border border-zinc-100 px-2.5 py-1.5 font-mono text-[10.5px]">
                          <div className="font-semibold text-indigo-700">{c.name}</div>
                          {c.args && <div className="text-zinc-500 break-all mt-0.5">{c.args.length > 240 ? `${c.args.slice(0, 240)}…` : c.args}</div>}
                          {c.result && <div className="text-zinc-600 whitespace-pre-wrap break-all mt-1 pt-1 border-t border-zinc-200/70">{c.result}</div>}
                        </div>
                      ))}
                    </div>
                  </details>
                ) : entry.kind === "assistant" ? (
                  <div key={`cur_a_${idx}`} className="flex items-start gap-2.5">
                    <div className="w-7 h-7 rounded-full bg-violet-100 text-violet-700 flex items-center justify-center shrink-0 mt-0.5">
                      <Sparkles className="w-3.5 h-3.5" />
                    </div>
                    <div className="flex-1 min-w-0 rounded-2xl rounded-tl-sm bg-white/90 border border-zinc-200/80 px-4 py-3 shadow-xs">
                      <MarkdownView content={entry.content} onCopy={onCopy} />
                    </div>
                  </div>
                ) : null
              )}
            </div>
          )}

          {/* Interleaved Thinking + Tool Calls + Hooks for current turn */}
          {(traceItems.length > 0 || hooksLog.length > 0) && (
            <div className="flex items-start gap-2.5">
              <div className="w-7 h-7 rounded-full bg-violet-100 flex items-center justify-center shrink-0 mt-0.5">
                <Wrench className="w-3.5 h-3.5 text-violet-600" />
              </div>
              <div className="flex-1 min-w-0 space-y-2.5">
                <div className="text-[11px] font-semibold text-zinc-500">
                  思考过程与工具调用（{traceItems.filter((x) => x.type === "thinking").length} 段思考 ·{" "}
                  {traceItems.filter((x) => x.type === "action").length} 次调用
                  {hooksLog.length > 0 ? ` · ${hooksLog.length} 次钩子审批` : ""}）
                </div>
                <InterleavedTraceList items={traceItems} defaultExpandAll onCopy={onCopy} />
                {hooksLog.length > 0 && (
                  <div className="rounded-lg border border-amber-200/80 bg-amber-50/50 p-2.5 space-y-1">
                    <div className="text-[10.5px] font-semibold text-amber-900 flex items-center gap-1">
                      <ShieldCheck className="w-3.5 h-3.5 text-amber-600" />
                      钩子审批记录
                    </div>
                    {hooksLog.map((h, i) => {
                      const rej = h.action === "reject" || h.ok === false;
                      return (
                        <div
                          key={i}
                          className="flex items-center justify-between gap-2 px-2 py-1 rounded bg-white border border-amber-200/60 text-[11px] font-mono"
                        >
                          <span className="truncate text-zinc-700">
                            {h.phase || "hook"} · {h.tool || h.hook_node || `#${i + 1}`}
                            {h.reason ? ` — ${h.reason}` : ""}
                          </span>
                          <span
                            className={`px-1.5 py-0.5 rounded text-[10px] font-semibold ${
                              rej ? "bg-rose-50 text-rose-700" : "bg-emerald-50 text-emerald-700"
                            }`}
                          >
                            {rej ? "拦截" : "放行"}
                          </span>
                        </div>
                      );
                    })}
                  </div>
                )}
              </div>
            </div>
          )}

          {/* Assistant Reply Bubble */}
          {data?.text && data.text.trim() && (
            <div className="flex items-start gap-2.5">
              <div className="w-7 h-7 rounded-full bg-violet-600 text-white flex items-center justify-center shrink-0 mt-0.5">
                <Sparkles className="w-3.5 h-3.5" />
              </div>
              <div className="flex-1 min-w-0 rounded-2xl rounded-tl-sm bg-white border border-zinc-200/90 px-4 py-3.5 shadow-xs">
                <MarkdownView content={data.text} onCopy={onCopy} />
              </div>
            </div>
          )}

          {/* Live Working Indicator inside Workbench */}
          {activeStreaming && (
            <div className="flex items-start gap-2.5">
              <div className="w-7 h-7 rounded-full bg-violet-100 flex items-center justify-center shrink-0 mt-0.5">
                <Loader2 className="w-3.5 h-3.5 text-violet-600 animate-spin" />
              </div>
              <div className="flex-1 min-w-0">
                <LiveWorkingBanner label="模型正在推理与调用挂载能力..." />
              </div>
            </div>
          )}

          {!activeStreaming && !data && !currentTurnUser && historyEntries.length === 0 && (
            <div className="h-48 flex flex-col items-center justify-center text-center text-xs text-zinc-400 gap-2">
              <MessageSquare className="w-6 h-6 text-zinc-300" />
              <div>尚无对话记录，可在下方输入临时指令直接发送运行</div>
            </div>
          )}
        </div>

        {/* Bottom Interactive Follow-up Composer (isolated from canvas YAML template prompt) */}
        {onSendFollowUp && (
          <div className="px-4 py-3 bg-white border-t border-zinc-200 shrink-0 space-y-1.5">
            <div className="flex items-end gap-2">
              <textarea
                rows={2}
                value={draft}
                onChange={(e) => setDraft(e.target.value)}
                onKeyDown={(e) => {
                  if ((e.metaKey || e.ctrlKey) && e.key === "Enter") {
                    e.preventDefault();
                    handleSend();
                  }
                }}
                placeholder={
                  hasSessionContext
                    ? "继续追问（Ctrl/⌘+Enter 发送，仅续跑当前节点，不修改画布默认模板）..."
                    : "输入临时指令运行（Ctrl/⌘+Enter 发送，发送后自动清空，不修改画布默认模板）..."
                }
                className="flex-1 px-3 py-2 text-xs border border-zinc-200 rounded-xl bg-zinc-50/70 focus:bg-white focus:outline-none focus:ring-1 focus:ring-violet-500 resize-none"
              />
              <button
                type="button"
                disabled={!draft.trim() || activeStreaming}
                onClick={handleSend}
                className="inline-flex items-center gap-1.5 px-3.5 py-2.5 rounded-xl bg-violet-600 text-white text-xs font-medium hover:bg-violet-700 disabled:opacity-45 whitespace-nowrap shrink-0"
              >
                {activeStreaming ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Send className="w-3.5 h-3.5" />}
                {hasSessionContext ? "发送追问" : "临时运行"}
              </button>
            </div>
            <div className="flex items-center justify-between gap-2 text-[10px] text-zinc-400 px-0.5">
              <span>
                {hasSessionContext
                  ? "续聊模式：沿用当前会话上下文，只续跑本节点，不改动画布提示词模板"
                  : "临时运行：仅本次生效，发送后清空，不改动画布提示词模板"}
              </span>
              {data?.session_id && (
                <span className="font-mono text-zinc-400 truncate max-w-[160px]" title={data.session_id}>
                  session: {data.session_id}
                </span>
              )}
            </div>
          </div>
        )}
      </div>
    </div>,
    document.body
  );
};

export const AgentReplyView: React.FC<{
  data: AgentOutputData;
  onCopy?: (text: string) => void;
  onOpenActions?: () => void;
  tokenPinned?: boolean;
  onTogglePinToken?: () => void;
  isRunning?: boolean;
  nodeLabel?: string;
  templatePrompt?: string;
  onSendFollowUp?: (text: string) => void;
  onResetSession?: () => void;
  /** Compact mode for floating/pinned popups: render only the core model reply. */
  compact?: boolean;
}> = ({
  data,
  onCopy,
  tokenPinned,
  onTogglePinToken,
  isRunning,
  nodeLabel,
  templatePrompt,
  onSendFollowUp,
  onResetSession,
  compact = false,
}) => {
  const [dataOpen, setDataOpen] = useState(false);
  const [copiedSess, setCopiedSess] = useState(false);
  const [copiedReply, setCopiedReply] = useState(false);
  const [workbenchOpen, setWorkbenchOpen] = useState(false);

  const usage = data.usage && typeof data.usage === "object" ? data.usage : null;
  const inTok = usage ? Number(usage.input_tokens ?? usage.prompt_tokens ?? 0) : 0;
  const outTok = usage ? Number(usage.output_tokens ?? usage.completion_tokens ?? 0) : 0;
  const cachedTok = usage ? Number(usage.cached_tokens ?? 0) : 0;
  const cacheHitPct = inTok > 0 && cachedTok > 0 ? Math.min(100, Math.round((cachedTok / inTok) * 100)) : 0;
  const totalTok = usage ? Number(usage.total_tokens ?? (inTok + outTok)) : 0;
  const compactions = Number(data.context?.meta?.compactions ?? 0);
  const hasUsage = Boolean(usage && (inTok > 0 || outTok > 0 || totalTok > 0));
  const stopInfo = data.stop_reason ? STOP_REASON_LABELS[data.stop_reason] : null;

  if (compact) {
    const hasText = Boolean(data.text && data.text.trim());
    const hasData = data.data !== null && data.data !== undefined;
    const copyPayload = hasText
      ? data.text || ""
      : hasData
        ? JSON.stringify(data.data, null, 2)
        : "";
    return (
      <div className="space-y-1.5">
        {(isRunning || data.streaming) && <LiveWorkingBanner />}
        <div
          data-agent-reply-compact="true"
          className="group relative bg-white border border-zinc-200/80 rounded-lg px-2.5 py-2"
        >
          <div className="absolute top-1.5 right-1.5 z-10 inline-flex items-center gap-0.5 p-0.5 rounded-md bg-white/92 backdrop-blur border border-zinc-200/70 shadow-xs opacity-0 group-hover:opacity-100 focus-within:opacity-100 transition-opacity">
            {copyPayload && (
              <button
                type="button"
                title="复制回复"
                onClick={() => {
                  navigator.clipboard?.writeText(copyPayload).catch(() => {});
                  setCopiedReply(true);
                  setTimeout(() => setCopiedReply(false), 1200);
                  onCopy?.(copyPayload);
                }}
                className="p-1 rounded text-zinc-500 hover:text-zinc-900 hover:bg-zinc-100"
              >
                {copiedReply ? <Check className="w-3 h-3 text-emerald-600" /> : <Copy className="w-3 h-3" />}
              </button>
            )}
            <button
              type="button"
              title="放大查看完整对话、思考与动作记录"
              onClick={() => setWorkbenchOpen(true)}
              className="p-1 rounded text-zinc-500 hover:text-violet-700 hover:bg-violet-50"
            >
              <Maximize2 className="w-3 h-3" />
            </button>
          </div>
          {hasText ? (
            <MarkdownView content={data.text || ""} onCopy={onCopy} />
          ) : hasData ? (
            <pre className="text-[11px] font-mono text-zinc-700 overflow-x-auto whitespace-pre-wrap break-all leading-relaxed">
              {JSON.stringify(data.data, null, 2)}
            </pre>
          ) : (
            <div className="text-[11px] text-zinc-400 italic">（无文本回复）</div>
          )}
        </div>
        <AgentWorkbenchModal
          open={workbenchOpen}
          onClose={() => setWorkbenchOpen(false)}
          nodeLabel={nodeLabel}
          templatePrompt={templatePrompt}
          data={data}
          isRunning={isRunning}
          onSendFollowUp={onSendFollowUp}
          onResetSession={onResetSession}
          onCopy={onCopy}
        />
      </div>
    );
  }

  return (
    <div className="space-y-2">
      {/* Live Working Banner when running / streaming */}
      {(isRunning || data.streaming) && <LiveWorkingBanner />}

      {/* Top Meta Header */}
      <div className="px-2.5 py-2 rounded-lg bg-violet-50/60 border border-violet-200/70 text-[10.5px] space-y-1.5">
        <div className="flex items-center justify-between gap-2 flex-wrap">
          <div className="flex items-center gap-1.5 flex-wrap">
            <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-violet-600 text-white font-mono font-semibold text-[10px] whitespace-nowrap">
              <Terminal className="w-2.5 h-2.5" />
              {data.harness}
            </span>
            {typeof data.turns === "number" && data.turns > 0 && (
              <span className="px-1.5 py-0.5 rounded bg-white border border-violet-200 text-violet-700 font-mono text-[10px] whitespace-nowrap">
                {data.turns} 轮
              </span>
            )}
            {Array.isArray(data.context?.messages) && data.context!.messages!.length > 0 && (
              <span
                className="px-1.5 py-0.5 rounded bg-white border border-zinc-200 text-zinc-600 font-mono text-[10px] whitespace-nowrap"
                title="当前会话上下文中已保存的消息条数（含历史对话）"
              >
                上下文 {data.context!.messages!.length} 条
              </span>
            )}
            {stopInfo && (
              <span className={`px-1.5 py-0.5 rounded border text-[10px] font-medium whitespace-nowrap ${stopInfo.cls}`}>
                {stopInfo.label}
              </span>
            )}
            {typeof data.duration_ms === "number" && (
              <span className="font-mono text-zinc-500 whitespace-nowrap">
                {(data.duration_ms / 1000).toFixed(2)}s
              </span>
            )}
          </div>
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
              className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-white border border-zinc-200 text-zinc-600 hover:text-zinc-900 font-mono text-[10px] max-w-[180px]"
            >
              {copiedSess ? (
                <Check className="w-2.5 h-2.5 text-emerald-600 shrink-0" />
              ) : (
                <Copy className="w-2.5 h-2.5 shrink-0" />
              )}
              <span className="truncate">{data.session_id}</span>
            </button>
          )}
        </div>

        {/* Token Usage Bar + Pin below node toggle */}
        {hasUsage && (
          <div className="flex items-center justify-between gap-2 pt-1 border-t border-violet-200/50 flex-wrap">
            <div className="flex items-center gap-2 font-mono text-[10.5px] text-zinc-600 flex-wrap">
              <span>
                输入 <strong className="text-zinc-800">{inTok}</strong>
              </span>
              <span className="text-zinc-300">·</span>
              <span>
                输出 <strong className="text-zinc-800">{outTok}</strong>
              </span>
              <span className="text-zinc-300">·</span>
              <span>
                总计 <strong className="text-violet-700">{totalTok}</strong> tok
              </span>
              {cacheHitPct > 0 && (
                <span
                  title={`Prompt 缓存命中 ${cachedTok} / ${inTok} tokens`}
                  className="px-1.5 py-0.5 rounded bg-emerald-50 border border-emerald-200/80 text-emerald-700 text-[10px]"
                >
                  缓存 {cacheHitPct}%
                </span>
              )}
              {compactions > 0 && (
                <span
                  title="长对话已自动触发安全压缩"
                  className="px-1.5 py-0.5 rounded bg-amber-50 border border-amber-200/80 text-amber-800 text-[10px] font-sans font-medium"
                >
                  已压缩 {compactions} 次
                </span>
              )}
            </div>
            {onTogglePinToken && (
              <button
                type="button"
                onClick={onTogglePinToken}
                title={tokenPinned ? "取消固定在节点下方" : "固定 Token 消耗到画布节点下方"}
                className={`inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] font-medium whitespace-nowrap transition-colors ${
                  tokenPinned
                    ? "bg-violet-600 text-white shadow-xs"
                    : "bg-white border border-violet-200 text-violet-700 hover:bg-violet-100"
                }`}
              >
                {tokenPinned ? <PinOff className="w-2.5 h-2.5" /> : <Pin className="w-2.5 h-2.5" />}
                {tokenPinned ? "已固定到节点" : "固定到节点下方"}
              </button>
            )}
          </div>
        )}
      </div>

      {/* Compact Markdown Reply Body (no trace clutter; zoom opens full Agent Workbench) */}
      <div className="bg-white border border-zinc-200/80 rounded-lg overflow-hidden">
        <div className="px-3 py-1.5 bg-zinc-50/80 border-b border-zinc-100 flex items-center justify-between gap-2">
          <span className="text-[10.5px] font-semibold text-zinc-600 inline-flex items-center gap-1 whitespace-nowrap">
            <MessageSquare className="w-3 h-3 text-violet-500" />
            模型回复
          </span>
          <div className="flex items-center gap-1 shrink-0">
            {data.text && data.text.trim() && (
              <button
                type="button"
                onClick={() => {
                  navigator.clipboard?.writeText(data.text || "").catch(() => {});
                  setCopiedReply(true);
                  setTimeout(() => setCopiedReply(false), 1200);
                  onCopy?.(data.text || "");
                }}
                className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] text-zinc-500 hover:text-zinc-800 hover:bg-zinc-200/60 whitespace-nowrap"
              >
                {copiedReply ? <Check className="w-2.5 h-2.5 text-emerald-600" /> : <Copy className="w-2.5 h-2.5" />}
                {copiedReply ? "已复制" : "复制"}
              </button>
            )}
            <button
              type="button"
              onClick={() => setWorkbenchOpen(true)}
              title="放大为完整 Agent 对话工作台（含思考、调用与上下文）"
              className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-white border border-zinc-200 text-[10px] text-zinc-600 hover:text-violet-700 hover:border-violet-200 whitespace-nowrap"
            >
              <Maximize2 className="w-2.5 h-2.5" />
              放大
            </button>
          </div>
        </div>
        <div className="px-3 py-2.5">
          {data.text && data.text.trim() ? (
            <MarkdownView content={data.text} onCopy={onCopy} />
          ) : (
            <div className="text-[11px] text-zinc-400 italic">（无文本回复）</div>
          )}
        </div>
      </div>

      {/* Unified Fullscreen Agent Workbench Modal */}
      <AgentWorkbenchModal
        open={workbenchOpen}
        onClose={() => setWorkbenchOpen(false)}
        nodeLabel={nodeLabel}
        templatePrompt={templatePrompt}
        data={data}
        isRunning={isRunning}
        onSendFollowUp={onSendFollowUp}
        onResetSession={onResetSession}
        onCopy={onCopy}
      />

      {/* Structured JSON data block */}
      {data.data !== null && data.data !== undefined && (
        <div className="rounded-lg border border-indigo-200/80 bg-white overflow-hidden">
          <button
            type="button"
            onClick={() => setDataOpen((v) => !v)}
            className="w-full px-2.5 py-1.5 bg-indigo-50/50 flex items-center justify-between text-[11px] font-medium text-indigo-800"
          >
            <span>提取的结构化数据 (data)</span>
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
  const hooksLog = Array.isArray(data.hooks_log) ? data.hooks_log : [];

  useEffect(() => {
    if (!modalOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setModalOpen(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [modalOpen]);

  return (
    <div className="space-y-2.5">
      <div className="flex items-center justify-between gap-2 px-1">
        <div className="text-[11px] text-zinc-500 truncate">
          时序轨迹 · <strong className="text-zinc-800">{thinkingCount}</strong> 段思考 ·{" "}
          <strong className="text-zinc-800">{actionsCount}</strong> 次动作
          {hooksLog.length > 0 ? ` · ${hooksLog.length} 次钩子` : ""}
        </div>
        {traceItems.length > 0 && (
          <button
            type="button"
            onClick={() => setModalOpen(true)}
            className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-white border border-zinc-200 text-[10.5px] text-zinc-600 hover:text-indigo-700 hover:border-indigo-200 whitespace-nowrap shrink-0"
          >
            <Maximize2 className="w-3 h-3" />
            放大查看
          </button>
        )}
      </div>

      {hooksLog.length > 0 && (
        <div className="rounded-lg border border-amber-200/80 bg-amber-50/40 p-2 space-y-1.5">
          <div className="text-[10.5px] font-semibold text-amber-900 flex items-center gap-1">
            <ShieldCheck className="w-3.5 h-3.5 text-amber-600" />
            钩子审批 / 校验记录 ({hooksLog.length})
          </div>
          <div className="space-y-1">
            {hooksLog.map((h, idx) => {
              const rejected = h.action === "reject" || h.ok === false;
              return (
                <div
                  key={idx}
                  className="flex items-center justify-between gap-2 px-2 py-1 rounded bg-white/90 border border-amber-200/60 text-[10.5px] font-mono"
                >
                  <span className="truncate text-zinc-700">
                    {h.phase || "hook"} · {h.tool || h.hook_node || `#${idx + 1}`}
                    {h.reason ? ` — ${h.reason}` : ""}
                  </span>
                  <span
                    className={`px-1.5 py-0.5 rounded text-[9.5px] font-semibold whitespace-nowrap ${
                      rejected ? "bg-rose-50 text-rose-700" : "bg-emerald-50 text-emerald-700"
                    }`}
                  >
                    {rejected ? "拦截" : "放行"}
                  </span>
                </div>
              );
            })}
          </div>
        </div>
      )}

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
                  <span className="text-sm font-semibold text-zinc-900 whitespace-nowrap">
                    思考与动作轨迹 ({thinkingCount} 思考 · {actionsCount} 动作)
                  </span>
                  <span className="px-1.5 py-0.5 rounded bg-violet-50 text-violet-700 font-mono text-[10.5px] truncate">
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
