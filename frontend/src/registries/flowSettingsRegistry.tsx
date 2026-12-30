/**
 * 流程设置分区注册表（Flow Settings Section Registry）：
 * 允许插件向 FlowSettingsPopover 注入流程级配置区（如 Harness 默认模型、后台 Trigger 调度管理等）。
 */
import React, { useCallback, useEffect, useState } from "react";
import { FlowDoc } from "../api";

export interface FlowSettingsSectionContext {
  projectId: string;
  flowDoc: FlowDoc | null;
  setFlowDoc: React.Dispatch<React.SetStateAction<FlowDoc | null>>;
  setDirty: React.Dispatch<React.SetStateAction<boolean>>;
}

export interface FlowSettingsSectionSpec {
  id: string;
  title: string;
  order?: number;
  when?: (ctx: FlowSettingsSectionContext) => boolean;
  render: (ctx: FlowSettingsSectionContext) => React.ReactNode;
}

const _FLOW_SETTINGS_SECTIONS = new Map<string, FlowSettingsSectionSpec>();

export function registerFlowSettingsSection(spec: FlowSettingsSectionSpec): void {
  if (!spec.id) return;
  _FLOW_SETTINGS_SECTIONS.set(spec.id, spec);
}

export function unregisterFlowSettingsSection(id: string): void {
  _FLOW_SETTINGS_SECTIONS.delete(id);
}

export function listFlowSettingsSections(
  ctx: FlowSettingsSectionContext
): FlowSettingsSectionSpec[] {
  return Array.from(_FLOW_SETTINGS_SECTIONS.values())
    .filter((s) => !s.when || s.when(ctx))
    .sort((a, b) => (a.order ?? 50) - (b.order ?? 50));
}

// --- 内置扩展分区 1：Harness 流程级默认模型覆盖 ---

const HarnessFlowDefaultsSection: React.FC<{ ctx: FlowSettingsSectionContext }> = ({ ctx }) => {
  const vars = (ctx.flowDoc?.vars || {}) as Record<string, any>;
  const prov = String(vars.harness_provider || "");
  const model = String(vars.harness_model || "");

  const updateVar = (key: string, val: string) => {
    ctx.setDirty(true);
    ctx.setFlowDoc((d) => {
      if (!d) return d;
      const nextVars = { ...(d.vars || {}) } as Record<string, any>;
      if (val.trim()) {
        nextVars[key] = val.trim();
      } else {
        delete nextVars[key];
      }
      return { ...d, vars: nextVars };
    });
  };

  return (
    <div className="space-y-2 pt-2 border-t border-zinc-100">
      <div className="text-[11px] font-semibold text-zinc-700">Agent Harness 默认模型（流程级覆盖）</div>
      <div className="grid grid-cols-2 gap-2">
        <div className="space-y-1">
          <label className="text-[10px] text-zinc-500">Provider</label>
          <select
            value={prov}
            onChange={(e) => updateVar("harness_provider", e.target.value)}
            className="w-full px-2 py-1 text-[11px] border border-zinc-200 rounded-md bg-white focus:outline-none focus:ring-1 focus:ring-indigo-500"
          >
            <option value="">继承环境</option>
            <option value="openai">openai</option>
            <option value="openai_compatible">openai_compatible（兼容 OpenAI / DeepSeek）</option>
            <option value="openai_siwc">openai_siwc（ChatGPT 订阅）</option>
            <option value="anthropic">anthropic</option>
            <option value="gemini">gemini</option>
            <option value="mock">mock（离线测试）</option>
          </select>
        </div>
        <div className="space-y-1">
          <label className="text-[10px] text-zinc-500">Model</label>
          <input
            value={model}
            onChange={(e) => updateVar("harness_model", e.target.value)}
            placeholder="如 deepseek-chat / gpt-5.4"
            className="w-full px-2 py-1 text-[11px] font-mono border border-zinc-200 rounded-md bg-white focus:outline-none focus:ring-1 focus:ring-indigo-500"
          />
        </div>
      </div>
    </div>
  );
};

registerFlowSettingsSection({
  id: "harness.flow_defaults",
  title: "Agent Harness 默认模型",
  order: 20,
  render: (ctx) => <HarnessFlowDefaultsSection ctx={ctx} />,
});

// --- 内置扩展分区 2：后台 Trigger 定时调度状态 ---

interface TriggerItem {
  id: string;
  flow_id: string;
  enabled: boolean;
  interval_s?: number;
  run_count?: number;
  max_runs?: number;
  stop_on_success?: boolean;
}

const FlowTriggersSection: React.FC<{ ctx: FlowSettingsSectionContext }> = ({ ctx }) => {
  const flowId = String(ctx.flowDoc?.id || "");
  const [items, setItems] = useState<TriggerItem[]>([]);
  const [loading, setLoading] = useState(false);

  const load = useCallback(async () => {
    if (!flowId) return;
    setLoading(true);
    try {
      const r = await fetch(`/api/triggers?project_id=${encodeURIComponent(ctx.projectId)}`);
      if (r.ok) {
        const data = await r.json();
        const all: TriggerItem[] = Array.isArray(data?.triggers) ? data.triggers : Array.isArray(data) ? data : [];
        setItems(all.filter((t) => t.flow_id === flowId));
      }
    } catch {
      // ignore
    } finally {
      setLoading(false);
    }
  }, [ctx.projectId, flowId]);

  useEffect(() => {
    void load();
  }, [load]);

  const cancelTrigger = async (tid: string) => {
    try {
      await fetch(`/api/triggers/${encodeURIComponent(tid)}/cancel`, { method: "POST" });
      void load();
    } catch {
      // ignore
    }
  };

  return (
    <div className="space-y-1.5 pt-2 border-t border-zinc-100">
      <div className="flex items-center justify-between">
        <span className="text-[11px] font-semibold text-zinc-700">后台定时调度 (Triggers)</span>
        <button
          type="button"
          onClick={() => void load()}
          className="text-[10px] text-indigo-600 hover:underline"
        >
          {loading ? "刷新中..." : "刷新"}
        </button>
      </div>
      {items.length === 0 ? (
        <div className="text-[10.5px] text-zinc-400">
          当前流程无活动调度（可通过 MCP{" "}
          <code className="px-1 py-0.5 rounded bg-zinc-100 font-mono text-[10px] text-zinc-600">
            schedule_flow
          </code>{" "}
          或{" "}
          <code className="px-1 py-0.5 rounded bg-zinc-100 font-mono text-[10px] text-zinc-600">
            /api/triggers
          </code>{" "}
          创建）。
        </div>
      ) : (
        <div className="space-y-1">
          {items.map((t) => (
            <div
              key={t.id}
              className="flex items-center justify-between gap-2 px-2 py-1 rounded-md bg-zinc-50 border border-zinc-200/80 text-[10.5px]"
            >
              <span className="font-mono text-zinc-700 truncate">
                {t.interval_s ? `每 ${t.interval_s}s` : "单次"} · 已跑 {t.run_count ?? 0}
                {t.max_runs ? `/${t.max_runs}` : ""}
                {t.stop_on_success ? " · 成功即停" : ""}
              </span>
              <button
                type="button"
                onClick={() => void cancelTrigger(t.id)}
                className="text-rose-600 hover:underline shrink-0"
              >
                取消
              </button>
            </div>
          ))}
        </div>
      )}
    </div>
  );
};

registerFlowSettingsSection({
  id: "core.flow_triggers",
  title: "后台定时调度",
  order: 30,
  when: (ctx) => Boolean(ctx.flowDoc?.id),
  render: (ctx) => <FlowTriggersSection ctx={ctx} />,
});
