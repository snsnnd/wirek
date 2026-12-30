import React from "react";
import {
  BaseEdge,
  EdgeLabelRenderer,
  EdgeProps,
  getSmoothStepPath,
} from "@xyflow/react";
import { api } from "../../api";

import { getPortBadgeClasses } from "../../registries/portRegistry";

export const portBadgeClasses = getPortBadgeClasses;

export function PortSmoothStepEdge(props: EdgeProps) {
  const {
    id,
    sourceX,
    sourceY,
    targetX,
    targetY,
    sourcePosition,
    targetPosition,
    style,
    markerEnd,
    label,
    selected,
    data,
  } = props;
  const meta = (data || {}) as {
    port?: string;
    siblingIndex?: number;
    siblingCount?: number;
    isLiveActive?: boolean;
    callCount?: number;
    isDimmed?: boolean;
  };
  const siblingCount = Number(meta.siblingCount || 1);
  const siblingIndex = Number(meta.siblingIndex || 0);
  const dx = targetX - sourceX;

  let centerX: number | undefined;
  if (siblingCount > 1 && dx > 30) {
    const midX = (sourceX + targetX) / 2;
    const spread = Math.min(18, Math.max(8, dx * 0.12));
    centerX = midX + (siblingIndex - (siblingCount - 1) / 2) * spread;
  }

  const [edgePath, defaultLabelX, defaultLabelY] = getSmoothStepPath({
    sourceX,
    sourceY,
    sourcePosition,
    targetX,
    targetY,
    targetPosition,
    borderRadius: 8,
    centerX,
  });

  // 同源同目标存在多条分支连线（如 pass + fail 共同汇入恢复节点）时，将标签贴在各自出口水平段，彻底避免重叠
  const useSourceAnchor = siblingCount > 1 && dx > 48;
  const labelX = useSourceAnchor ? sourceX + Math.min(34, Math.max(22, dx * 0.22)) : defaultLabelX;
  const labelY = useSourceAnchor ? sourceY : defaultLabelY;
  const port = String(meta.port || "out");

  return (
    <>
      <BaseEdge id={id} path={edgePath} markerEnd={markerEnd} style={style} />
      {label ? (
        <EdgeLabelRenderer>
          <div
            style={{
              position: "absolute",
              transform: `translate(-50%, -50%) translate(${labelX}px, ${labelY}px)`,
              pointerEvents: "none",
              opacity: meta.isDimmed ? 0.14 : 1,
              transition: "opacity 160ms ease",
            }}
            className={`px-1.5 py-0.5 rounded text-[10px] font-medium leading-none border shadow-xs whitespace-nowrap transition-colors ${portBadgeClasses(
              port,
              selected,
              Boolean(meta.isLiveActive),
              Number(meta.callCount || 0)
            )}`}
          >
            {label}
          </div>
        </EdgeLabelRenderer>
      ) : null}
    </>
  );
}

export async function hydrateContextOutputs(
  projectId: string,
  records: Record<string, any>,
  fallbackRecords?: Record<string, any>
): Promise<Record<string, any>> {
  const targets: Array<{ nid: string; rec: any; act: any; sid: string }> = [];
  for (const [nid, rec] of Object.entries(records || {})) {
    const act = rec?.actual ?? rec?.meta?.body_json ?? rec;
    if (
      act &&
      typeof act === "object" &&
      typeof act.session_id === "string" &&
      act.session_id.trim() &&
      act.context &&
      typeof act.context === "object" &&
      typeof act.messages_count === "number"
    ) {
      targets.push({ nid, rec, act, sid: act.session_id.trim() });
    }
  }
  if (targets.length === 0) return records;
  const updates: Record<string, any> = {};
  await Promise.all(
    targets.map(async ({ nid, rec, act, sid }) => {
      try {
        const detail = await api.getHarnessSession(projectId, sid);
        const ctx = (detail as any).context || act.context;
        const usage =
          (detail as any).usage ||
          (ctx && typeof ctx === "object" ? ctx.meta?.usage : null) ||
          act.usage ||
          {};
        // 上下文节点统计的是挂在 harness.context 自身 cap 上的共享工具数；
        // 会话文件中的 capabilities.active_tools 还包含下游 Agent 自身挂载的工具，不能混用。
        const tools = typeof act.tools_count === "number" ? act.tools_count : 0;
        const refreshed = {
          ...act,
          session_id: (detail as any).session_id || sid,
          context: ctx,
          messages_count:
            typeof (detail as any).messages_count === "number"
              ? (detail as any).messages_count
              : act.messages_count,
          tools_count: tools,
          estimated_tokens: Number(
            ctx?.meta?.estimated_tokens ?? act.estimated_tokens ?? 0
          ),
          turns: (detail as any).turns ?? ctx?.meta?.turns ?? act.turns ?? 0,
          usage,
          refreshed_from_session: true,
        };
        updates[nid] = { ...rec, actual: refreshed };
      } catch {
        // 非持久化会话：尝试从同一次运行中相同 session_id 的 Agent/Model 输出回填最终上下文
        let fallbackCtx: any = null;
        let fallbackUsage: any = {};
        let fallbackTurns: any = 0;
        for (const other of Object.values(fallbackRecords || {})) {
          const oact = (other as any)?.actual ?? (other as any);
          if (
            oact &&
            typeof oact === "object" &&
            String(oact.session_id || "") === sid &&
            oact.context &&
            typeof oact.context === "object"
          ) {
            fallbackCtx = oact.context;
            fallbackUsage = oact.usage || fallbackCtx?.meta?.usage || {};
            fallbackTurns = oact.turns ?? fallbackCtx?.meta?.turns ?? 0;
            break;
          }
        }
        if (fallbackCtx) {
          updates[nid] = {
            ...rec,
            actual: {
              ...act,
              context: fallbackCtx,
              messages_count: Array.isArray(fallbackCtx.messages)
                ? fallbackCtx.messages.length
                : act.messages_count,
              tools_count: typeof act.tools_count === "number" ? act.tools_count : 0,
              estimated_tokens: Number(
                fallbackCtx?.meta?.estimated_tokens ?? act.estimated_tokens ?? 0
              ),
              turns: fallbackTurns,
              usage: fallbackUsage,
              refreshed_from_run: true,
            },
          };
        }
      }
    })
  );
  if (Object.keys(updates).length === 0) return records;
  return { ...records, ...updates };
}

let _elkPromise: Promise<any> | null = null;
export function getElkInstance(): Promise<any> {
  if (!_elkPromise) {
    _elkPromise = import("elkjs/lib/elk.bundled.js").then((mod: any) => {
      const ELK = mod.default || mod;
      return new ELK();
    });
  }
  return _elkPromise;
}
