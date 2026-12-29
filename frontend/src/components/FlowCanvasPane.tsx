import "@xyflow/react/dist/style.css";
import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  addEdge,
  Background,
  BaseEdge,
  Connection,
  Controls,
  Edge,
  EdgeLabelRenderer,
  EdgeProps,
  getSmoothStepPath,
  MarkerType,
  MiniMap,
  Node,
  ReactFlow,
  ReactFlowProvider,
  useEdgesState,
  useNodesState,
  useReactFlow,
  useStore,
  ViewportPortal,
} from "@xyflow/react";
import {
  ArrowUpRight,
  CheckCircle2,
  Clock,
  Columns2,
  Copy,
  FlipHorizontal2,
  FlipVertical2,
  GitBranch,
  LayoutGrid,
  Loader2,
  Maximize2,
  Minimize2,
  Pin,
  PinOff,
  Play,
  Plus,
  Redo2,
  Rows2,
  Save,
  SlidersHorizontal,
  Square,
  Terminal,
  Trash2,
  Undo2,
  X,
  XCircle,
} from "lucide-react";
import { api, DataFilePreview, DataFileSummary, FlowDoc, FlowListItem, HarnessSessionSummary, InterfaceCollection, InterfaceEndpoint, LiveRunOutput, PluginMcpToolMeta, PluginPack, PluginSkillMeta, StepMeta } from "../api";
import { CascadingAddMenu } from "./CascadingAddMenu";
import { formatShortcut, matchesShortcut, ShortcutConfig } from "../shortcuts";
import { CodeEditor } from "./CodeEditor";
import { FlowNodeCard, FlowNodeData } from "./FlowNodeCard";
import { StructuredOutputView } from "./StructuredOutputView";
import { Select } from "./Select";
import { NodeBottomStack, NODE_BOTTOM_ORDER, getNodeBottomStackRect } from "./NodeBottomStack";
import { AgentWorkbenchModal, LiveWorkingBanner, isAgentOutput } from "./AgentOutputPanel";

function portBadgeClasses(
  port: string,
  selected?: boolean,
  isLiveActive?: boolean,
  callCount?: number
): string {
  if (isLiveActive) {
    if (port === "hook") return "bg-amber-500 text-white border-amber-600 shadow-sm animate-pulse";
    if (port === "cap") return "bg-violet-600 text-white border-violet-700 shadow-sm animate-pulse";
    return "bg-blue-600 text-white border-blue-700 shadow-sm animate-pulse";
  }
  if (selected) return "bg-indigo-50 text-indigo-700 border-indigo-300";
  if (port === "cap") {
    return callCount && callCount > 0
      ? "bg-violet-100/95 text-violet-800 border-violet-300 font-semibold"
      : "bg-violet-50/95 text-violet-700 border-violet-200/90";
  }
  if (port === "hook") {
    return callCount && callCount > 0
      ? "bg-amber-100/95 text-amber-800 border-amber-300 font-semibold"
      : "bg-amber-50/95 text-amber-700 border-amber-200/90";
  }
  if (port === "pass" || port === "true" || port === "confirm") return "bg-emerald-50/95 text-emerald-700 border-emerald-200/90";
  if (port === "fail" || port === "false" || port === "error" || port === "reject") return "bg-rose-50/95 text-rose-700 border-rose-200/90";
  if (port === "body") return "bg-indigo-50/95 text-indigo-700 border-indigo-200/90";
  if (port === "done") return "bg-amber-50/95 text-amber-700 border-amber-200/90";
  return "bg-white/95 text-zinc-600 border-zinc-200/90";
}

function PortSmoothStepEdge(props: EdgeProps) {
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

async function hydrateContextOutputs(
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
        const tools = Array.isArray(ctx?.capabilities?.active_tools)
          ? ctx.capabilities.active_tools.length
          : act.tools_count ?? 0;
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
          const fallbackTools = Array.isArray(fallbackCtx?.capabilities?.active_tools)
            ? fallbackCtx.capabilities.active_tools.length
            : act.tools_count ?? 0;
          updates[nid] = {
            ...rec,
            actual: {
              ...act,
              context: fallbackCtx,
              messages_count: Array.isArray(fallbackCtx.messages)
                ? fallbackCtx.messages.length
                : act.messages_count,
              tools_count: fallbackTools,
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

const nodeTypes = { flowNode: FlowNodeCard };
const edgeTypes = { portSmoothStep: PortSmoothStepEdge };

let _elkPromise: Promise<any> | null = null;
function getElkInstance(): Promise<any> {
  if (!_elkPromise) {
    _elkPromise = import("elkjs/lib/elk.bundled.js").then((mod: any) => {
      const ELK = mod.default || mod;
      return new ELK();
    });
  }
  return _elkPromise;
}

export interface FlowCanvasPaneProps {
  projectId: string;
  flowId: string;
  atoms: StepMeta[];
  packs: PluginPack[];
  portLabels: Record<string, string>;
  allFlows: FlowListItem[];
  interfaces: InterfaceCollection[];
  environments: Array<{ name: string; description?: string }>;
  activeEnv: string;
  onSelectEnv: (env: string) => void;
  scriptActionMap: Record<string, string>;
  harnessSessions?: HarnessSessionSummary[];
  harnessLoadRequest?: { flowId: string; sessionId: string; seq: number } | null;
  harnessNewSessionRequest?: { flowId: string; seq: number } | null;
  pendingInsertSubflow: { flow: FlowListItem; seq: number } | null;
  shortcuts: ShortcutConfig;
  onOpenFlowTab: (flowId: string) => void;
  onOpenScriptTab: (scriptName: string) => void;
  onRunOutput: (output: LiveRunOutput) => void;
  fsTick?: { tick: number; changed: string[] };
  onDirtyChange?: (dirty: boolean) => void;
  onSaved: () => void;
}

type PaletteEntry =
  | { kind: "subflow"; key: string; flow: FlowListItem }
  | { kind: "atom"; key: string; atom: StepMeta };

const FlowCanvasInner: React.FC<FlowCanvasPaneProps> = ({
  projectId,
  flowId,
  atoms,
  packs,
  portLabels,
  allFlows,
  interfaces,
  environments,
  activeEnv,
  onSelectEnv,
  scriptActionMap,
  harnessSessions = [],
  harnessLoadRequest = null,
  harnessNewSessionRequest = null,
  pendingInsertSubflow,
  shortcuts,
  onOpenFlowTab,
  onOpenScriptTab,
  onRunOutput,
  fsTick,
  onDirtyChange,
  onSaved,
}) => {
  const { screenToFlowPosition, fitView } = useReactFlow();
  const nodeLookup = useStore((s: any) => s?.nodeLookup);
  const canvasWrapRef = useRef<HTMLDivElement | null>(null);
  const lastMouseRef = useRef<{ clientX: number; clientY: number } | null>(null);

  const [flowDoc, setFlowDoc] = useState<FlowDoc | null>(null);
  const [nodes, setNodes, onNodesChange] = useNodesState<Node<FlowNodeData>>([]);
  const [edges, setEdges, onEdgesChange] = useEdgesState<Edge>([]);
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);
  const [selectedEdgeId, setSelectedEdgeId] = useState<string | null>(null);

  // Floating in-place Node Inspector + Output popover state
  const [inspectedNodeId, setInspectedNodeId] = useState<string | null>(null);
  const [popoverPos, setPopoverPos] = useState<{ x: number; y: number }>({ x: 260, y: 80 });
  const [popoverExpanded, setPopoverExpanded] = useState<boolean>(false);
  const [showOutputCol, setShowOutputCol] = useState<boolean>(true);
  const [nodeOutputs, setNodeOutputs] = useState<Record<string, any>>({});
  const [nodeLiveActivity, setNodeLiveActivity] = useState<Record<string, string>>({});
  const [edgeCallCounts, setEdgeCallCounts] = useState<Record<string, number>>({});
  const [pulsedTargets, setPulsedTargets] = useState<Record<string, number>>({});

  // Pinned multi-output dock (watch multiple waveforms / JSON outputs side-by-side)
  const pinStorageKey = `wirek_pinned_outputs:${projectId}:${flowId}`;
  const [pinnedNodeIds, setPinnedNodeIds] = useState<string[]>(() => {
    try {
      const raw = localStorage.getItem(`wirek_pinned_outputs:${projectId}:${flowId}`);
      const parsed = raw ? JSON.parse(raw) : [];
      return Array.isArray(parsed) ? parsed.filter((x) => typeof x === "string") : [];
    } catch {
      return [];
    }
  });
  const [pinnedDockOpen, setPinnedDockOpen] = useState<boolean>(false);
  const [pinnedCols, setPinnedCols] = useState<1 | 2>(1);

  useEffect(() => {
    try {
      const raw = localStorage.getItem(pinStorageKey);
      const parsed = raw ? JSON.parse(raw) : [];
      const ids = Array.isArray(parsed) ? parsed.filter((x) => typeof x === "string") : [];
      setPinnedNodeIds(ids);
      setPinnedDockOpen(ids.length > 0);
    } catch {
      setPinnedNodeIds([]);
      setPinnedDockOpen(false);
    }
  }, [pinStorageKey]);

  const togglePinNode = useCallback(
    (nid: string) => {
      setPinnedNodeIds((prev) => {
        const exists = prev.includes(nid);
        const next = exists ? prev.filter((id) => id !== nid) : [...prev, nid];
        try {
          localStorage.setItem(pinStorageKey, JSON.stringify(next));
        } catch {
          // ignore storage quota errors
        }
        if (!exists) {
          setPinnedDockOpen(true);
          if (next.length >= 2) setPinnedCols(2);
        } else if (next.length === 0) {
          setPinnedDockOpen(false);
        }
        return next;
      });
    },
    [pinStorageKey]
  );

  const clearPinnedNodes = useCallback(() => {
    setPinnedNodeIds([]);
    setPinnedDockOpen(false);
    try {
      localStorage.removeItem(pinStorageKey);
    } catch {
      // ignore
    }
  }, [pinStorageKey]);

  // 节点下方固定实时输出弹窗（位于画布坐标系，随节点/缩放同步变化）
  const belowPinStorageKey = `wirek_below_outputs:${projectId}:${flowId}`;
  const [pinnedBelowNodeIds, setPinnedBelowNodeIds] = useState<string[]>(() => {
    try {
      const raw = localStorage.getItem(`wirek_below_outputs:${projectId}:${flowId}`);
      const parsed = raw ? JSON.parse(raw) : [];
      return Array.isArray(parsed) ? parsed.filter((x) => typeof x === "string") : [];
    } catch {
      return [];
    }
  });

  useEffect(() => {
    try {
      const raw = localStorage.getItem(belowPinStorageKey);
      const parsed = raw ? JSON.parse(raw) : [];
      const ids = Array.isArray(parsed) ? parsed.filter((x) => typeof x === "string") : [];
      setPinnedBelowNodeIds(ids);
    } catch {
      setPinnedBelowNodeIds([]);
    }
  }, [belowPinStorageKey]);

  const toggleBelowPin = useCallback(
    (nid: string) => {
      setPinnedBelowNodeIds((prev) => {
        const exists = prev.includes(nid);
        const next = exists ? prev.filter((id) => id !== nid) : [...prev, nid];
        try {
          if (next.length === 0) localStorage.removeItem(belowPinStorageKey);
          else localStorage.setItem(belowPinStorageKey, JSON.stringify(next));
        } catch {
          // ignore storage quota errors
        }
        return next;
      });
    },
    [belowPinStorageKey]
  );

  // Node right-click context menu
  const [nodeCtxMenu, setNodeCtxMenu] = useState<{
    nodeId: string;
    x: number;
    y: number;
    anchorRect: DOMRect | null;
  } | null>(null);

  // Top-toolbar Flow settings popover
  const [flowSettingsOpen, setFlowSettingsOpen] = useState<boolean>(false);
  const [varsDraft, setVarsDraft] = useState<string>("{}");
  const [varsError, setVarsError] = useState<string>("");

  // Quick-add command palette (triggered by shortcut, button, or blank-canvas double-click)
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [palettePos, setPalettePos] = useState<{ x: number; y: number } | null>(null);
  const [paletteInsertFlowPos, setPaletteInsertFlowPos] = useState<{ x: number; y: number } | null>(
    null
  );
  const [paletteQuery, setPaletteQuery] = useState("");
  const [paletteActiveIdx, setPaletteActiveIdx] = useState(0);

  const [saving, setSaving] = useState(false);
  const [running, setRunning] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const activeJobIdRef = useRef<string | null>(null);
  const cancelRequestedRef = useRef(false);
  const [pendingDecision, setPendingDecision] = useState<{
    jobId: string;
    prompt_id: string;
    node_id: string;
    title: string;
    message: string;
    options: Array<{ value: string; label: string; description?: string }>;
    allow_input: boolean;
    input_placeholder: string;
    confirm_label: string;
    reject_label: string;
  } | null>(null);
  const [decisionAnchor, setDecisionAnchor] = useState<{
    left: number;
    top: number;
    placement: "bottom" | "top" | "dock";
  }>({ left: 0, top: 0, placement: "dock" });
  const [decisionChoice, setDecisionChoice] = useState<string>("");
  const [decisionComment, setDecisionComment] = useState<string>("");
  const [decisionSubmitting, setDecisionSubmitting] = useState<boolean>(false);
  const [dataFiles, setDataFiles] = useState<DataFileSummary[]>([]);
  const [availableSkills, setAvailableSkills] = useState<PluginSkillMeta[]>([]);
  const [availableMcpTools, setAvailableMcpTools] = useState<PluginMcpToolMeta[]>([]);
  const [customTagInputs, setCustomTagInputs] = useState<Record<string, string>>({});
  const [showAdvancedParams, setShowAdvancedParams] = useState(false);
  const [detachedOutputNodeId, setDetachedOutputNodeId] = useState<string | null>(null);
  const [detachedOutputPos, setDetachedOutputPos] = useState<{ x: number; y: number } | null>(null);
  const detachedOutputRef = useRef<HTMLDivElement | null>(null);
  const [pinnedTokenNodeIds, setPinnedTokenNodeIds] = useState<string[]>([]);
  const [workbenchNodeId, setWorkbenchNodeId] = useState<string | null>(null);
  const togglePinTokenNode = useCallback((nid: string) => {
    setPinnedTokenNodeIds((prev) =>
      prev.includes(nid) ? prev.filter((id) => id !== nid) : [...prev, nid]
    );
  }, []);

  const resetNodeSession = useCallback((nid: string) => {
    setNodeOutputs((prev) => {
      if (!(nid in prev)) return prev;
      const next = { ...prev };
      delete next[nid];
      return next;
    });
    setNodes((nds) =>
      nds.map((n) => (n.id === nid ? { ...n, data: { ...n.data, status: "idle" } } : n))
    );
    showToast("已清空当前对话，下次发送将开启新会话（不改动画布模板）");
  }, [setNodes]);
  useEffect(() => {
    setShowAdvancedParams(false);
  }, [inspectedNodeId]);
  useEffect(() => {
    let alive = true;
    api
      .listPluginSkills(projectId || "", true)
      .then((res) => {
        if (!alive) return;
        setAvailableSkills(res.skills || []);
        setAvailableMcpTools(res.mcp_tools || []);
      })
      .catch(() => {});
    return () => {
      alive = false;
    };
  }, [projectId]);
  const [dataPreview, setDataPreview] = useState<DataFilePreview | null>(null);
  const [dataPreviewError, setDataPreviewError] = useState("");
  const [dataPreviewLoading, setDataPreviewLoading] = useState(false);
  const [toast, setToast] = useState<string>("");
  const [dirty, setDirty] = useState<boolean>(false);
  useEffect(() => {
    onDirtyChange?.(dirty);
  }, [dirty, onDirtyChange]);
  const [reloadNonce, setReloadNonce] = useState<number>(0);
  const [externalDiskChanged, setExternalDiskChanged] = useState<boolean>(false);
  type CanvasSnapshot = { nodes: Node<FlowNodeData>[]; edges: Edge[] };
  const [past, setPast] = useState<CanvasSnapshot[]>([]);
  const [future, setFuture] = useState<CanvasSnapshot[]>([]);
  const lastInsertSeq = useRef<number>(0);
  const lastSelfSaveAtRef = useRef<number>(0);
  const lastHandledFsTickRef = useRef<number>(0);
  const lastLoadedHarnessSessionRef = useRef<string>("");
  const lastHandledNewSessionSeqRef = useRef<number>(0);

  const atomMap = useMemo(() => {
    const m = new Map<string, StepMeta>();
    atoms.forEach((a) => m.set(a.action, a));
    return m;
  }, [atoms]);
  const atomMapRef = useRef(atomMap);
  atomMapRef.current = atomMap;
  const portLabelsRef = useRef(portLabels);
  portLabelsRef.current = portLabels;
  const scriptActionMapRef = useRef(scriptActionMap);
  scriptActionMapRef.current = scriptActionMap;

  const showToast = (msg: string) => {
    setToast(msg);
    setTimeout(() => setToast((cur) => (cur === msg ? "" : cur)), 2500);
  };

  const clampPopoverPosition = useCallback(
    (rawX: number, rawY: number, width: number, height: number) => {
      const rect = canvasWrapRef.current?.getBoundingClientRect();
      if (!rect) return { x: Math.max(16, rawX), y: Math.max(56, rawY) };
      const maxX = Math.max(16, rect.width - width - 16);
      const maxY = Math.max(56, rect.height - height - 16);
      return {
        x: Math.min(Math.max(16, rawX), maxX),
        y: Math.min(Math.max(56, rawY), maxY),
      };
    },
    []
  );

  const openNodePopoverNearEvent = useCallback(
    (nodeId: string, anchorRect?: DOMRect | null) => {
      setSelectedNodeId(nodeId);
      setInspectedNodeId(nodeId);
      setNodeCtxMenu(null);
      setFlowSettingsOpen(false);
      setPaletteOpen(false);
      const rect = canvasWrapRef.current?.getBoundingClientRect();
      const cardW = popoverExpanded ? 740 : showOutputCol ? 580 : 328;
      const cardH = 420;
      if (rect && anchorRect) {
        const nodeLeft = anchorRect.left - rect.left;
        const nodeRight = anchorRect.right - rect.left;
        const nodeTop = anchorRect.top - rect.top;
        const nodeBottom = anchorRect.bottom - rect.top;
        const gap = 14;
        if (nodeRight + gap + cardW <= rect.width - 12) {
          setPopoverPos(clampPopoverPosition(nodeRight + gap, nodeTop - 24, cardW, cardH));
        } else if (nodeLeft - gap - cardW >= 12) {
          setPopoverPos(clampPopoverPosition(nodeLeft - gap - cardW, nodeTop - 24, cardW, cardH));
        } else {
          const belowY = nodeBottom + gap;
          const aboveY = nodeTop - gap - cardH;
          const chosenY = belowY + cardH <= rect.height - 12 ? belowY : Math.max(56, aboveY);
          setPopoverPos(clampPopoverPosition(nodeLeft - 40, chosenY, cardW, cardH));
        }
      } else if (rect) {
        setPopoverPos(
          clampPopoverPosition(
            Math.round((rect.width - cardW) / 2),
            Math.round((rect.height - cardH) / 2),
            cardW,
            cardH
          )
        );
      }
    },
    [clampPopoverPosition, popoverExpanded, showOutputCol]
  );

  const openQuickAddPalette = useCallback(
    (clientX?: number, clientY?: number) => {
      setNodeCtxMenu(null);
      setFlowSettingsOpen(false);
      setPaletteQuery("");
      setPaletteActiveIdx(0);
      const rect = canvasWrapRef.current?.getBoundingClientRect();
      if (rect && typeof clientX === "number" && typeof clientY === "number") {
        const relX = clientX - rect.left;
        const relY = clientY - rect.top;
        setPalettePos(clampPopoverPosition(relX, relY, 336, 380));
        setPaletteInsertFlowPos(screenToFlowPosition({ x: clientX, y: clientY }));
      } else if (rect) {
        setPalettePos(
          clampPopoverPosition(Math.round((rect.width - 336) / 2), 72, 336, 380)
        );
        setPaletteInsertFlowPos(
          screenToFlowPosition({
            x: rect.left + rect.width / 2,
            y: rect.top + rect.height / 2,
          })
        );
      }
      setPaletteOpen(true);
    },
    [clampPopoverPosition, screenToFlowPosition]
  );

  // Drag handler for floating popover header
  const startPopoverDrag = (e: React.MouseEvent) => {
    if ((e.target as HTMLElement).closest("button")) return;
    e.preventDefault();
    const startX = e.clientX;
    const startY = e.clientY;
    const initPos = { ...popoverPos };
    const cardW = popoverExpanded ? 740 : showOutputCol ? 580 : 328;
    const cardH = 420;
    const onMove = (ev: MouseEvent) => {
      const next = clampPopoverPosition(
        initPos.x + (ev.clientX - startX),
        initPos.y + (ev.clientY - startY),
        cardW,
        cardH
      );
      setPopoverPos(next);
    };
    const onUp = () => {
      window.removeEventListener("mousemove", onMove);
      window.removeEventListener("mouseup", onUp);
    };
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", onUp);
  };

  // Drag handler for detached node output window
  const startDetachedDrag = (e: React.MouseEvent) => {
    if ((e.target as HTMLElement).closest("button")) return;
    e.preventDefault();
    const container = canvasWrapRef.current;
    const rect = container?.getBoundingClientRect();
    const cardW = detachedOutputRef.current?.getBoundingClientRect().width || 440;
    const cardH =
      detachedOutputRef.current?.getBoundingClientRect().height ||
      Math.min(560, Math.max(240, (rect?.height ?? 700) - 76));
    const init = detachedOutputPos || {
      x: Math.max(12, (rect?.width ?? 1200) - cardW - 16),
      y: 56,
    };
    const startX = e.clientX;
    const startY = e.clientY;
    const onMove = (ev: MouseEvent) => {
      setDetachedOutputPos(
        clampPopoverPosition(init.x + (ev.clientX - startX), init.y + (ev.clientY - startY), cardW, cardH)
      );
    };
    const onUp = () => {
      window.removeEventListener("mousemove", onMove);
      window.removeEventListener("mouseup", onUp);
    };
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", onUp);
  };

  const pushHistory = useCallback(() => {
    setPast((p) => [
      ...p.slice(-39),
      {
        nodes: nodes.map((n) => ({
          ...n,
          data: { ...n.data, params: { ...(n.data.params || {}) } },
        })),
        edges: edges.map((e) => ({ ...e })),
      },
    ]);
    setFuture([]);
    setDirty(true);
  }, [nodes, edges]);

  const handleUndo = useCallback(() => {
    setPast((prev) => {
      if (prev.length === 0) return prev;
      const last = prev[prev.length - 1];
      setFuture((f) => [{ nodes, edges }, ...f.slice(0, 39)]);
      setNodes(last.nodes);
      setEdges(last.edges);
      setDirty(true);
      showToast("已撤销");
      return prev.slice(0, -1);
    });
  }, [nodes, edges, setNodes, setEdges]);

  const handleRedo = useCallback(() => {
    setFuture((prev) => {
      if (prev.length === 0) return prev;
      const next = prev[0];
      setPast((p) => [...p.slice(-39), { nodes, edges }]);
      setNodes(next.nodes);
      setEdges(next.edges);
      setDirty(true);
      showToast("已重做");
      return prev.slice(1);
    });
  }, [nodes, edges, setNodes, setEdges]);

  const selectedNodeIds = useMemo(() => {
    const marked = nodes.filter((n) => Boolean((n as any).selected)).map((n) => n.id);
    if (marked.length > 0) return marked;
    return selectedNodeId ? [selectedNodeId] : [];
  }, [nodes, selectedNodeId]);

  const selectedFlipX = useMemo(
    () =>
      selectedNodeIds.length > 0 &&
      selectedNodeIds.every((id) => Boolean(nodes.find((n) => n.id === id)?.data.flipX)),
    [nodes, selectedNodeIds]
  );
  const selectedFlipY = useMemo(
    () =>
      selectedNodeIds.length > 0 &&
      selectedNodeIds.every((id) => Boolean(nodes.find((n) => n.id === id)?.data.flipY)),
    [nodes, selectedNodeIds]
  );

  // 翻转节点自身端口方向（位置保持不变）：x = 输入/输出左右互换，y = 能力/钩子端口上下互换
  const handleFlip = useCallback(
    (axis: "x" | "y", targetIds?: string[]) => {
      if (nodes.length === 0) return;
      let ids = targetIds && targetIds.length > 0 ? targetIds : [];
      if (ids.length === 0) {
        const marked = nodes.filter((n) => Boolean((n as any).selected)).map((n) => n.id);
        ids = marked.length > 0 ? marked : selectedNodeId ? [selectedNodeId] : [];
      }
      const valid = new Set(ids.filter((id) => nodes.some((n) => n.id === id)));
      if (valid.size === 0) {
        showToast("请先选中要翻转的节点（也可右键节点直接翻转）");
        return;
      }
      pushHistory();
      setNodes((nds) =>
        nds.map((n) => {
          if (!valid.has(n.id)) return n;
          if (axis === "x") {
            return { ...n, data: { ...n.data, flipX: !n.data.flipX } };
          }
          return { ...n, data: { ...n.data, flipY: !n.data.flipY } };
        })
      );
      const count = valid.size;
      if (axis === "x") {
        showToast(count > 1 ? `已水平翻转 ${count} 个节点` : "已水平翻转节点（输入/输出左右互换）");
      } else {
        showToast(count > 1 ? `已垂直翻转 ${count} 个节点` : "已垂直翻转节点（能力/钩子端口上下镜像）");
      }
      setNodeCtxMenu(null);
    },
    [nodes, selectedNodeId, pushHistory, setNodes]
  );

  const startNodeCount = useMemo(
    () => nodes.filter((n) => Boolean(n.data.isStart)).length,
    [nodes]
  );

  const canvasFlipX = useMemo(
    () => nodes.length > 0 && nodes.every((n) => Boolean(n.data.flipX)),
    [nodes]
  );
  const canvasFlipY = useMemo(
    () => nodes.length > 0 && nodes.every((n) => Boolean(n.data.flipY)),
    [nodes]
  );

  // 工具栏画布翻转：镜像全部节点坐标，并同步翻转全部节点的端口方向
  const handleFlipCanvas = useCallback(
    (axis: "x" | "y") => {
      if (nodes.length === 0) return;
      pushHistory();
      const boxes = nodes.map((n) => {
        const outPorts =
          Array.isArray(n.data.ports) && n.data.ports.length > 0 ? n.data.ports : ["out"];
        const w = Math.max(220, Math.round((n as any).measured?.width || (n as any).width || 240));
        const defaultH = n.data.save_as ? 94 : outPorts.length > 2 ? 88 : 68;
        const h = Math.max(56, Math.round((n as any).measured?.height || (n as any).height || defaultH));
        return { id: n.id, x: n.position.x, y: n.position.y, w, h };
      });
      const boxById = new Map(boxes.map((b) => [b.id, b]));
      if (axis === "x") {
        const minX = Math.min(...boxes.map((b) => b.x));
        const maxX = Math.max(...boxes.map((b) => b.x + b.w));
        setNodes((nds) =>
          nds.map((n) => {
            const b = boxById.get(n.id);
            if (!b) return n;
            return {
              ...n,
              position: { x: Math.round(minX + maxX - (b.x + b.w)), y: n.position.y },
              data: { ...n.data, flipX: !n.data.flipX },
            };
          })
        );
        showToast(canvasFlipX ? "已水平翻转画布：从左到右布局" : "已水平翻转画布：从右到左布局");
      } else {
        const minY = Math.min(...boxes.map((b) => b.y));
        const maxY = Math.max(...boxes.map((b) => b.y + b.h));
        setNodes((nds) =>
          nds.map((n) => {
            const b = boxById.get(n.id);
            if (!b) return n;
            return {
              ...n,
              position: { x: n.position.x, y: Math.round(minY + maxY - (b.y + b.h)) },
              data: { ...n.data, flipY: !n.data.flipY },
            };
          })
        );
        showToast(canvasFlipY ? "已垂直翻转画布：端口恢复顶部" : "已垂直翻转画布：能力/钩子端口镜像到底部");
      }
      setTimeout(() => {
        fitView({ padding: 0.25, duration: 220 });
      }, 30);
    },
    [nodes, canvasFlipX, canvasFlipY, pushHistory, setNodes, fitView]
  );

  const toggleStartNode = useCallback(
    (nodeId: string) => {
      const target = nodes.find((n) => n.id === nodeId);
      if (!target) return;
      const nextOn = !target.data.isStart;
      if (nextOn) {
        const count = nodes.filter((n) => Boolean(n.data.isStart)).length + 1;
        const maxW = Math.max(1, Math.min(16, Number(flowDoc?.max_workers ?? 4) || 4));
        if (count > maxW) {
          window.alert(
            `启动节点数量（${count}）超过最大并发数（${maxW}），超出的启动节点将按并发上限排队执行。可在「流程设置 → 启动节点并发上限」中调整。`
          );
        }
      }
      pushHistory();
      setNodes((nds) =>
        nds.map((n) =>
          n.id === nodeId ? { ...n, data: { ...n.data, isStart: nextOn } } : n
        )
      );
      setNodeCtxMenu(null);
      showToast(nextOn ? "已设为启动节点" : "已取消启动节点");
    },
    [nodes, flowDoc?.max_workers, pushHistory, setNodes]
  );

  // Persist/restore last node outputs per flow so page refresh does not clear results
  useEffect(() => {
    const key = `wirek_node_outputs:${projectId}:${flowId}`;
    const timer = window.setTimeout(() => {
      try {
        if (Object.keys(nodeOutputs).length === 0) {
          localStorage.removeItem(key);
        } else {
          localStorage.setItem(key, JSON.stringify(nodeOutputs));
        }
      } catch {
        // ignore storage quota / serialization errors
      }
    }, 200);
    return () => window.clearTimeout(timer);
  }, [nodeOutputs, projectId, flowId]);

  // Load flow document
  useEffect(() => {
    let alive = true;
    setSelectedNodeId(null);
    setSelectedEdgeId(null);
    setInspectedNodeId(null);
    setNodeCtxMenu(null);
    lastLoadedHarnessSessionRef.current = "";
    let restoredOutputs: Record<string, any> = {};
    try {
      const raw = localStorage.getItem(`wirek_node_outputs:${projectId}:${flowId}`);
      if (raw) {
        const parsed = JSON.parse(raw);
        if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
          restoredOutputs = parsed as Record<string, any>;
        }
      }
    } catch {
      restoredOutputs = {};
    }
    setNodeOutputs({});
    api
      .getFlow(projectId, flowId)
      .then((doc) => {
        if (!alive) return;
        setFlowDoc(doc);
        setVarsDraft(JSON.stringify(doc.vars || {}, null, 2));
        setVarsError("");
        const curAtoms = atomMapRef.current;
        const curPortLabels = portLabelsRef.current;
        const curScriptMap = scriptActionMapRef.current;
        const actionByNodeId = new Map<string, string>(
          (doc.nodes || []).map((n: any) => [String(n.id), String(n.action || "")])
        );
        const filteredRestored: Record<string, any> = {};
        for (const [nid, val] of Object.entries(restoredOutputs)) {
          const act = actionByNodeId.get(nid) || "";
          if (act === "harness.agent" || act === "harness.model") continue;
          filteredRestored[nid] = val;
        }
        setNodeOutputs(filteredRestored);
        hydrateContextOutputs(projectId, filteredRestored)
          .then((hydrated) => {
            if (!alive) return;
            setNodeOutputs((prev) => {
              const next = { ...prev };
              let changed = false;
              for (const [nid, rec] of Object.entries(hydrated)) {
                if (rec === filteredRestored[nid]) continue;
                const cur = next[nid];
                if (!cur) continue;
                const curSid = cur?.actual?.session_id || cur?.session_id;
                const newSid = rec?.actual?.session_id || rec?.session_id;
                if (!curSid || curSid === newSid) {
                  next[nid] = rec;
                  changed = true;
                }
              }
              return changed ? next : prev;
            });
          })
          .catch(() => {});
        const rfNodes: Node<FlowNodeData>[] = (doc.nodes || []).map((n, idx) => {
          const meta = curAtoms.get(n.action);
          return {
            id: n.id,
            type: "flowNode",
            position: {
              x: typeof n.x === "number" ? n.x : 60 + idx * 290,
              y: typeof n.y === "number" ? n.y : 140,
            },
            data: {
              label: n.label || meta?.label || n.action,
              action: n.action,
              color: meta?.color || "#3b82f6",
              save_as: n.save_as || "",
              params: n.params || {},
              ports: meta?.ports || ["out"],
              top_ports: meta?.top_ports || [],
              flipX: Boolean((n as any).flip_x),
              flipY: Boolean((n as any).flip_y),
              isStart: Boolean((n as any).start_node),
              portLabels: curPortLabels,
              status: filteredRestored[n.id]
                ? (filteredRestored[n.id]?.ok ?? true)
                  ? "ok"
                  : "error"
                : "idle",
              scriptName: curScriptMap[n.action],
              onJumpSubflow: onOpenFlowTab,
              onJumpScript: onOpenScriptTab,
            },
          };
        });
        const rfEdges: Edge[] = (doc.edges || []).map((e, i) => {
          const port = e.port || "out";
          const lbl = curPortLabels[port] ? curPortLabels[port] : undefined;
          const isCap = port === "cap";
          const isHook = port === "hook";
          const strokeColor = isCap ? "#7c3aed" : isHook ? "#f59e0b" : "#94a3b8";
          return {
            id: `e_${e.from}_${e.to}_${port}_${i}`,
            source: e.from,
            target: e.to,
            sourceHandle: port,
            label: lbl,
            type: "smoothstep",
            markerEnd: { type: MarkerType.ArrowClosed, color: strokeColor },
            style: {
              stroke: strokeColor,
              strokeWidth: isCap || isHook ? 1.8 : 1.75,
              ...(isCap || isHook ? { strokeDasharray: "5 3" } : {}),
            },
          };
        });
        setNodes(rfNodes);
        setEdges(rfEdges);
        setDirty(false);
        setExternalDiskChanged(false);
        setPast([]);
        setFuture([]);
      })
      .catch((err) => {
        if (alive) showToast(`加载失败: ${err.message}`);
      });
    return () => {
      alive = false;
    };
  }, [projectId, flowId, reloadNonce]);

  // 仅在点击会话记录时加载指定 Harness 会话；打开 Flow 默认作为新会话（不自动加载历史）
  useEffect(() => {
    if (!flowId || nodes.length === 0) return;
    if (!harnessLoadRequest || harnessLoadRequest.flowId !== flowId) return;
    const sid = harnessLoadRequest.sessionId;
    const loadKey = `${flowId}:${sid}:explicit:${harnessLoadRequest.seq}`;
    if (!sid) return;
    if (lastLoadedHarnessSessionRef.current === loadKey) return;
    const targetNodes = nodes.filter(
      (n) => n.data.action === "harness.agent" || n.data.action === "harness.model"
    );
    if (targetNodes.length === 0) return;
    // 若 Flow 中存在匹配 session_id 的 harness.context 节点，优先加载到它下游的 Agent/Model
    let target = targetNodes[0];
    const ctxNode = nodes.find(
      (n) =>
        n.data.action === "harness.context" &&
        String(n.data.params?.session_id || "") === sid
    );
    if (ctxNode) {
      const outEdge = edges.find((e) => e.source === ctxNode.id && (e.sourceHandle || "out") === "out");
      const mapped = outEdge ? targetNodes.find((n) => n.id === outEdge.target) : null;
      if (mapped) target = mapped;
    }
    lastLoadedHarnessSessionRef.current = loadKey;
    api
      .getHarnessSession(projectId, sid)
      .then((detail) => {
        const msgs = Array.isArray(detail.messages) ? detail.messages : [];
        const lastAssistant = [...msgs]
          .reverse()
          .find((m: any) => m?.role === "assistant" && m?.content !== undefined && m?.content !== null);
        const assistantText =
          lastAssistant && typeof lastAssistant.content === "string"
            ? lastAssistant.content
            : lastAssistant
              ? JSON.stringify(lastAssistant.content, null, 2)
              : "";
        const context = detail.context || {
          schema: "harness.context.v2",
          session_id: detail.session_id,
          system: detail.system || [],
          messages: msgs,
          artifacts: detail.artifacts || {},
          capabilities: detail.capabilities || {},
          meta: { turns: detail.turns || 0, usage: detail.usage || {} },
        };
        const loadedStep = {
          node_id: target.id,
          action: target.data.action,
          label: target.data.label || target.data.action,
          ok: true,
          duration_ms: 0,
          actual: {
            harness: `harness.session/${detail.session_id}`,
            session_id: detail.session_id,
            provider: "",
            model: "",
            text: assistantText,
            data: null,
            thinking: [],
            actions: [],
            trace: [],
            turns: detail.turns || 0,
            stop_reason: "",
            usage: detail.usage || {},
            budget_state: {},
            hooks_log: [],
            context,
            flow_id: detail.flow_id || flowId,
          },
        };
        setNodeOutputs((prev) => ({ ...prev, [target.id]: loadedStep }));
        setNodes((nds) =>
          nds.map((n) =>
            n.id === target.id ? { ...n, data: { ...n.data, status: "ok" } } : n
          )
        );
      })
      .catch(() => {
        lastLoadedHarnessSessionRef.current = "";
      });
  }, [flowId, projectId, nodes, edges, harnessLoadRequest]);

  // 右键资源管理器 Flow →「新开会话」：清除 Harness Agent/Model 当前对话输出，等待下一次运行创建新会话
  useEffect(() => {
    if (!harnessNewSessionRequest || harnessNewSessionRequest.flowId !== flowId) return;
    if (lastHandledNewSessionSeqRef.current === harnessNewSessionRequest.seq) return;
    lastHandledNewSessionSeqRef.current = harnessNewSessionRequest.seq;
    lastLoadedHarnessSessionRef.current = "";
    setWorkbenchNodeId(null);
    setDetachedOutputNodeId(null);
    setInspectedNodeId(null);
    const harnessNodeIds = new Set(
      nodes
        .filter((n) => n.data.action === "harness.agent" || n.data.action === "harness.model")
        .map((n) => n.id)
    );
    if (harnessNodeIds.size > 0) {
      setNodeOutputs((prev) => {
        const next = { ...prev };
        for (const nid of harnessNodeIds) delete next[nid];
        return next;
      });
      setNodes((nds) =>
        nds.map((n) =>
          harnessNodeIds.has(n.id)
            ? { ...n, data: { ...n.data, status: "idle" } }
            : n
        )
      );
    }
  }, [harnessNewSessionRequest, flowId, nodes]);

  // Live reload when external Agent/CLI/MCP edits this flow on disk
  useEffect(() => {
    if (!fsTick || fsTick.tick === 0) return;
    // 同一个文件变更 tick 只处理一次，避免 running/dirty 状态变化时重复触发旧事件而清空节点输出
    if (lastHandledFsTickRef.current === fsTick.tick) return;
    const myPath = `flows/${flowId}.yaml`;
    if (!fsTick.changed.some((c) => c === myPath || c === `flows/${flowId}.yml`)) {
      lastHandledFsTickRef.current = fsTick.tick;
      return;
    }
    lastHandledFsTickRef.current = fsTick.tick;
    if (Date.now() - lastSelfSaveAtRef.current < 2500) return;
    if (running) {
      setExternalDiskChanged(true);
      showToast("磁盘文件已外部更新（运行结束后点击「加载磁盘版本」同步）");
    } else if (!dirty) {
      setExternalDiskChanged(false);
      setReloadNonce((n) => n + 1);
      showToast("已从磁盘同步最新改动");
    } else {
      setExternalDiskChanged(true);
      showToast("磁盘文件已外部更新（点击右上角「加载磁盘版本」同步）");
    }
  }, [fsTick, flowId, dirty, running]);

  const addSubflowNode = useCallback(
    (target: FlowListItem, pos?: { x: number; y: number }) => {
      const id = `sub_${Date.now().toString(36).slice(-4)}`;
      const position = pos || { x: 100 + nodes.length * 60, y: 120 + (nodes.length % 3) * 80 };
      const newNode: Node<FlowNodeData> = {
        id,
        type: "flowNode",
        position,
        data: {
          label: target.id,
          action: "control.call_flow",
          color: "#4f46e5",
          save_as: "",
          params: { flow_id: target.id, env: "", isolate_vars: false },
          ports: ["pass", "fail"],
          portLabels,
          status: "idle",
          onJumpSubflow: onOpenFlowTab,
          onJumpScript: onOpenScriptTab,
        },
      };
      pushHistory();
      setNodes((nds) => [...nds, newNode]);
      setSelectedNodeId(id);
      showToast(`已插入子流程 ${target.id}`);
    },
    [nodes.length, onOpenFlowTab, onOpenScriptTab, pushHistory, setNodes]
  );

  useEffect(() => {
    if (
      pendingInsertSubflow &&
      pendingInsertSubflow.seq !== lastInsertSeq.current &&
      pendingInsertSubflow.flow.id !== flowId
    ) {
      lastInsertSeq.current = pendingInsertSubflow.seq;
      addSubflowNode(pendingInsertSubflow.flow);
    }
  }, [pendingInsertSubflow, flowId, addSubflowNode]);

  const addInterfaceNode = (
    ep: InterfaceEndpoint,
    col: InterfaceCollection,
    pos?: { x: number; y: number }
  ) => {
    const id = `api_${Date.now().toString(36).slice(-4)}`;
    const httpMeta = atomMap.get("http.request");
    const params: Record<string, any> = {
      method: (ep.method || "GET").toUpperCase(),
      path: ep.path || "/",
      expect_status: 200,
    };
    if (Array.isArray(ep.headers) && ep.headers.length > 0) {
      params.headers = Object.fromEntries(ep.headers.map((h) => [h, ""]));
    }
    if (ep.body !== undefined && ep.body !== null) {
      params.json = ep.body;
    } else if (ep.has_body) {
      params.json = {};
    }
    const newNode: Node<FlowNodeData> = {
      id,
      type: "flowNode",
      position: pos || { x: 120 + nodes.length * 50, y: 120 + (nodes.length % 3) * 70 },
      data: {
        label: ep.summary || `${params.method} ${params.path}`,
        action: "http.request",
        color: httpMeta?.color || "#2563eb",
        save_as: "",
        params,
        ports: httpMeta?.ports && httpMeta.ports.length ? httpMeta.ports : ["out"],
        portLabels,
        status: "idle",
        onJumpSubflow: onOpenFlowTab,
        onJumpScript: onOpenScriptTab,
      },
    };
    pushHistory();
    setNodes((nds) => [...nds, newNode]);
    setSelectedNodeId(id);
    setPaletteOpen(false);
    openNodePopoverNearEvent(id);
    showToast(`已插入接口 ${params.method} ${params.path} (${col.title || col.name})`);
  };

  const addActionNode = (
    atom: StepMeta,
    pos?: { x: number; y: number },
    overrides?: { label?: string; params?: Record<string, any> }
  ) => {
    const id = `n_${Date.now().toString(36).slice(-4)}`;
    const defaults: Record<string, any> = {};
    const props = atom.params_schema?.properties || {};
    Object.entries(props).forEach(([k, v]: [string, any]) => {
      if (v && v.default !== undefined) defaults[k] = v.default;
    });
    const mergedParams = overrides?.params ? { ...defaults, ...overrides.params } : defaults;
    const newNode: Node<FlowNodeData> = {
      id,
      type: "flowNode",
      position: pos || { x: 120 + nodes.length * 50, y: 120 + (nodes.length % 3) * 70 },
      data: {
        label: overrides?.label || atom.label || atom.action,
        action: atom.action,
        color: atom.color || "#3b82f6",
        save_as: "",
        params: mergedParams,
        ports: atom.ports && atom.ports.length ? atom.ports : ["out"],
        top_ports: atom.top_ports && atom.top_ports.length ? atom.top_ports : [],
        portLabels,
        status: "idle",
        scriptName: scriptActionMap[atom.action],
        onJumpSubflow: onOpenFlowTab,
        onJumpScript: onOpenScriptTab,
      },
    };
    pushHistory();
    setNodes((nds) => [...nds, newNode]);
    setSelectedNodeId(id);
    setPaletteOpen(false);
    openNodePopoverNearEvent(id);
  };

  const duplicateNodeById = (nodeId: string) => {
    const src = nodes.find((n) => n.id === nodeId);
    if (!src) return;
    const newId = `${src.id.slice(0, 6)}_${Date.now().toString(36).slice(-3)}`;
    const clone: Node<FlowNodeData> = {
      ...src,
      id: newId,
      position: { x: src.position.x + 48, y: src.position.y + 48 },
      data: {
        ...src.data,
        label: `${src.data.label || src.data.action} (副本)`,
        params: JSON.parse(JSON.stringify(src.data.params || {})),
        status: "idle",
      },
    };
    pushHistory();
    setNodes((nds) => [...nds, clone]);
    setSelectedNodeId(newId);
    setNodeCtxMenu(null);
    showToast("已复制节点");
  };

  const deleteNodeById = useCallback(
    (targetId: string) => {
      if (!targetId) return;
      pushHistory();
      setNodes((nds) => nds.filter((n) => n.id !== targetId));
      setEdges((eds) => eds.filter((e) => e.source !== targetId && e.target !== targetId));
      if (selectedNodeId === targetId) setSelectedNodeId(null);
      if (inspectedNodeId === targetId) setInspectedNodeId(null);
      if (detachedOutputNodeId === targetId) setDetachedOutputNodeId(null);
      setPinnedBelowNodeIds((prev) => {
        if (!prev.includes(targetId)) return prev;
        const next = prev.filter((id) => id !== targetId);
        try {
          if (next.length === 0) localStorage.removeItem(belowPinStorageKey);
          else localStorage.setItem(belowPinStorageKey, JSON.stringify(next));
        } catch {
          // ignore
        }
        return next;
      });
      setNodeCtxMenu(null);
    },
    [inspectedNodeId, pushHistory, selectedNodeId, setEdges, setNodes, detachedOutputNodeId, belowPinStorageKey]
  );

  const deleteEdgeById = useCallback(
    (edgeId: string) => {
      if (!edgeId) return;
      pushHistory();
      setEdges((eds) => eds.filter((e) => e.id !== edgeId));
      setSelectedEdgeId((cur) => (cur === edgeId ? null : cur));
      showToast("已删除连线");
    },
    [pushHistory, setEdges]
  );

  const handleAutoLayout = useCallback(async () => {
    if (nodes.length === 0) return;
    try {
      const reverseLayout = nodes.every((n) => Boolean(n.data.flipX));
      const elk = await getElkInstance();
      const nodePortsMap = new Map<string, string[]>();
      const elkNodes = nodes.map((n) => {
        const outPorts =
          Array.isArray(n.data.ports) && n.data.ports.length > 0 ? n.data.ports : ["out"];
        nodePortsMap.set(n.id, outPorts);
        const w = Math.max(220, Math.round((n as any).measured?.width || (n as any).width || 240));
        const defaultH = n.data.save_as ? 94 : outPorts.length > 2 ? 88 : 68;
        const h = Math.max(56, Math.round((n as any).measured?.height || (n as any).height || defaultH));
        return {
          id: n.id,
          width: w,
          height: h,
          layoutOptions: {
            "org.eclipse.elk.portConstraints": "FIXED_ORDER",
          },
          ports: [
            {
              id: `${n.id}::in`,
              layoutOptions: { "org.eclipse.elk.port.side": reverseLayout ? "EAST" : "WEST" },
            },
            ...outPorts.map((p, idx) => ({
              id: `${n.id}::out::${p}`,
              layoutOptions: {
                "org.eclipse.elk.port.side": reverseLayout ? "WEST" : "EAST",
                "org.eclipse.elk.port.index": String(idx),
              },
            })),
          ],
        };
      });

      const nodeIds = new Set(nodes.map((n) => n.id));
      const elkEdges = edges
        .filter((e) => nodeIds.has(e.source) && nodeIds.has(e.target) && e.source !== e.target)
        .map((e, idx) => {
          const validPorts = nodePortsMap.get(e.source) || ["out"];
          const rawPort = e.sourceHandle || "out";
          const usePort = validPorts.includes(rawPort) ? rawPort : validPorts[0];
          return {
            id: e.id || `edge_${idx}`,
            sources: [`${e.source}::out::${usePort}`],
            targets: [`${e.target}::in`],
          };
        });

      const laid = await elk.layout({
        id: "root",
        layoutOptions: {
          "elk.algorithm": "layered",
          "elk.direction": reverseLayout ? "LEFT" : "RIGHT",
          "elk.layered.spacing.nodeNodeBetweenLayers": "88",
          "elk.spacing.nodeNode": "42",
          "elk.spacing.edgeNode": "28",
          "elk.layered.crossingMinimization.strategy": "LAYER_SWEEP",
          "elk.layered.nodePlacement.strategy": "NETWORK_SIMPLEX",
          "elk.layered.considerModelOrder.strategy": "NODES_AND_EDGES",
          "elk.separateConnectedComponents": "true",
          "elk.spacing.componentComponent": "72",
          "elk.padding": "[top=60,left=60,bottom=60,right=60]",
        },
        children: elkNodes,
        edges: elkEdges,
      });

      const posMap = new Map<string, { x: number; y: number }>();
      for (const ch of laid.children || []) {
        if (typeof ch.x === "number" && typeof ch.y === "number") {
          posMap.set(ch.id, { x: Math.round(ch.x), y: Math.round(ch.y) });
        }
      }

      pushHistory();
      setNodes((nds) =>
        nds.map((n) => {
          const p = posMap.get(n.id);
          return p ? { ...n, position: p } : n;
        })
      );
      showToast("已自动整理布局");
      setTimeout(() => {
        fitView({ padding: 0.25, duration: 250 });
      }, 30);
    } catch (err: any) {
      showToast(`自动整理失败: ${err?.message || String(err)}`);
    }
  }, [nodes, edges, pushHistory, setNodes, fitView]);

  const onConnect = useCallback(
    (conn: Connection) => {
      if (conn.source && conn.target) {
        if (conn.source === conn.target) {
          showToast("不能将节点连接到自身");
          return;
        }
        // 流程/能力图必须是有向无环图（环路会导致运行预检失败）
        const adj = new Map<string, string[]>();
        for (const e of edges) {
          if (!e.source || !e.target) continue;
          const arr = adj.get(e.source) || [];
          arr.push(e.target);
          adj.set(e.source, arr);
        }
        const stack = [conn.target];
        const seen = new Set<string>();
        let wouldCycle = false;
        while (stack.length > 0) {
          const cur = stack.pop()!;
          if (cur === conn.source) {
            wouldCycle = true;
            break;
          }
          if (seen.has(cur)) continue;
          seen.add(cur);
          for (const nxt of adj.get(cur) || []) stack.push(nxt);
        }
        if (wouldCycle) {
          showToast("检测到环路：流程/能力图不能有向成环，循环请改用 control.loop / control.while");
          return;
        }
      }
      pushHistory();
      const port = conn.sourceHandle || "out";
      const curPortLabels = portLabelsRef.current;
      const lbl = curPortLabels[port] ? curPortLabels[port] : undefined;
      const isCap = port === "cap";
      const isHook = port === "hook";
      const strokeColor = isCap ? "#7c3aed" : isHook ? "#f59e0b" : "#94a3b8";
      setEdges((eds) =>
        addEdge(
          {
            ...conn,
            label: lbl,
            type: "smoothstep",
            markerEnd: { type: MarkerType.ArrowClosed, color: strokeColor },
            style: {
              stroke: strokeColor,
              strokeWidth: isCap || isHook ? 1.8 : 1.75,
              ...(isCap || isHook ? { strokeDasharray: "5 3" } : {}),
            },
          },
          eds
        )
      );
    },
    [edges, pushHistory, setEdges]
  );

  const onDragOver = useCallback((e: React.DragEvent) => {
    if (e.dataTransfer.types.includes("application/x-wirek-flow")) {
      e.preventDefault();
      e.dataTransfer.dropEffect = "copy";
    }
  }, []);

  const onDrop = useCallback(
    (e: React.DragEvent) => {
      const raw = e.dataTransfer.getData("application/x-wirek-flow");
      if (!raw) return;
      e.preventDefault();
      try {
        const target = JSON.parse(raw) as FlowListItem;
        if (target.id === flowId) {
          showToast("不能直接递归调用当前流程自身");
          return;
        }
        const pos = screenToFlowPosition({ x: e.clientX, y: e.clientY });
        addSubflowNode(target, pos);
      } catch {
        // ignore
      }
    },
    [flowId, screenToFlowPosition, addSubflowNode]
  );

  const buildPayload = (): FlowDoc => {
    const base: Record<string, any> = { ...(flowDoc || {}) };
    const effMode = String(flowDoc?.mode || "once").trim() || "once";
    base.mode = effMode;
    delete base.canvas_flip_x;
    delete base.canvas_flip_y;
    delete base.parallel;
    base.max_workers = Math.max(
      1,
      Math.min(16, Number(flowDoc?.max_workers ?? 4) || 4)
    );
    if (effMode === "dataset") {
      if (flowDoc?.dataset_file !== undefined) {
        const trimmed = String(flowDoc.dataset_file || "").trim();
        if (trimmed) base.dataset_file = trimmed;
        else delete base.dataset_file;
      }
    } else if (effMode === "repeat") {
      base.repeat = {
        count: Math.max(1, Number(flowDoc?.repeat?.count ?? 1) || 1),
        interval_ms: Math.max(0, Number(flowDoc?.repeat?.interval_ms ?? 0) || 0),
      };
    }
    return {
      ...base,
      id: flowId,
      name: flowId,
      description: flowDoc?.description || "",
      category: flowDoc?.category || "",
      default_env: flowDoc?.default_env || "",
      project_id: projectId,
      vars: flowDoc?.vars || {},
      resources: flowDoc?.resources || {},
      nodes: nodes.map((n) => ({
        id: n.id,
        action: n.data.action,
        label: n.data.label,
        params: n.data.params || {},
        save_as: n.data.save_as || undefined,
        x: Math.round(n.position.x),
        y: Math.round(n.position.y),
        flip_x: n.data.flipX || undefined,
        flip_y: n.data.flipY || undefined,
        start_node: n.data.isStart || undefined,
      })),
      edges: edges.map((e) => ({
        from: e.source,
        to: e.target,
        port: e.sourceHandle || "out",
      })),
    };
  };

  const handleSave = async () => {
    setSaving(true);
    try {
      lastSelfSaveAtRef.current = Date.now();
      const saved = await api.saveFlow(projectId, buildPayload());
      setFlowDoc(saved);
      setDirty(false);
      onSaved();
      showToast("已保存");
    } catch (err: any) {
      showToast(`保存失败: ${err.message}`);
    } finally {
      setSaving(false);
    }
  };

  const handleCancelRun = async () => {
    const jobId = activeJobIdRef.current;
    cancelRequestedRef.current = true;
    if (!jobId) return;
    setCancelling(true);
    try {
      await api.cancelJob(jobId);
      showToast("正在停止运行...");
    } catch (err: any) {
      showToast(`停止失败: ${err.message || String(err)}`);
    }
  };

  const handleSubmitDecision = async (action: "confirm" | "reject") => {
    if (!pendingDecision || decisionSubmitting) return;
    setDecisionSubmitting(true);
    try {
      await api.submitJobInput(pendingDecision.jobId, {
        prompt_id: pendingDecision.prompt_id,
        action,
        choice: decisionChoice,
        comment: decisionComment.trim(),
      });
      setPendingDecision(null);
    } catch (err: any) {
      showToast(`提交决策失败: ${err.message || String(err)}`);
    } finally {
      setDecisionSubmitting(false);
    }
  };

  useEffect(() => {
    if (!pendingDecision) return;
    const updateAnchor = () => {
      const container = canvasWrapRef.current;
      if (!container) return;
      const cRect = container.getBoundingClientRect();
      const nodeEl = pendingDecision.node_id
        ? (container.querySelector(`.react-flow__node[data-id="${CSS.escape(pendingDecision.node_id)}"]`) as HTMLElement | null)
        : null;
      if (!nodeEl) {
        setDecisionAnchor({ left: 0, top: 0, placement: "dock" });
        return;
      }
      const nRect = nodeEl.getBoundingClientRect();
      const popW = 360;
      const popH = 340;
      const rawLeft = nRect.left - cRect.left + nRect.width / 2 - popW / 2;
      const left = Math.max(12, Math.min(rawLeft, cRect.width - popW - 12));
      const stackRect = pendingDecision.node_id
        ? getNodeBottomStackRect(container, pendingDecision.node_id)
        : null;
      const belowTop = stackRect
        ? stackRect.bottom - cRect.top + 12
        : nRect.bottom - cRect.top + 12;
      const aboveTop = nRect.top - cRect.top - popH - 12;
      if (belowTop + 220 <= cRect.height) {
        setDecisionAnchor({ left, top: Math.max(12, belowTop), placement: "bottom" });
      } else if (aboveTop >= 12) {
        setDecisionAnchor({ left, top: aboveTop, placement: "top" });
      } else {
        setDecisionAnchor({ left, top: Math.max(12, Math.min(belowTop, cRect.height - 260)), placement: "bottom" });
      }
    };
    updateAnchor();
    const timer = window.setInterval(updateAnchor, 180);
    window.addEventListener("resize", updateAnchor);
    return () => {
      window.clearInterval(timer);
      window.removeEventListener("resize", updateAnchor);
    };
  }, [pendingDecision]);

  const handleRun = async (overrideArg?: { nodeId: string; prompt: string } | React.MouseEvent) => {
    if (running) return;
    const overrideOpts =
      overrideArg && typeof overrideArg === "object" && "nodeId" in overrideArg
        ? overrideArg
        : undefined;
    cancelRequestedRef.current = false;
    setCancelling(false);
    setRunning(true);
    setNodeLiveActivity({});
    setPulsedTargets({});

    const payload = buildPayload();
    let runPayload: any = payload;
    let partialSubgraphIds: Set<string> | null = null;
    let preservedContext: any = null;
    let preservedSessionId = "";

    if (overrideOpts) {
      const targetId = overrideOpts.nodeId;
      const prevOut = nodeOutputs[targetId];
      const prevRaw = prevOut?.meta?.body_json ?? prevOut?.actual ?? prevOut?.output;
      const prevCtx =
        prevRaw && typeof prevRaw === "object" && prevRaw.context && typeof prevRaw.context === "object"
          ? prevRaw.context
          : null;
      preservedContext = prevCtx;
      preservedSessionId = prevRaw && typeof prevRaw === "object" ? String(prevRaw.session_id || "") : "";

      if (prevCtx) {
        // 有状态续聊：提取目标节点 + 其挂载的 cap/hook 能力子图 + 上游 harness.context 上下文节点
        const subIds = new Set<string>([targetId]);
        const queue: string[] = [targetId];
        while (queue.length > 0) {
          const cur = queue.shift()!;
          for (const ed of payload.edges || []) {
            if (ed.from !== cur) continue;
            const p = ed.port || "out";
            // 从目标节点仅沿 cap/hook 走；能力/钩子内部子图可继续沿任意出边展开
            if (cur === targetId && p !== "cap" && p !== "hook") continue;
            if (!subIds.has(ed.to)) {
              subIds.add(ed.to);
              queue.push(ed.to);
            }
          }
        }
        // 把上游 harness.context 节点一并纳入本轮执行，保持上下文节点状态/落盘可见
        const payloadNodeMap = new Map<string, any>((payload.nodes || []).map((n: any) => [n.id, n]));
        const contextParentIds = new Set<string>();
        for (const ed of payload.edges || []) {
          if (!subIds.has(ed.to)) continue;
          const src = payloadNodeMap.get(ed.from);
          if (src && src.action === "harness.context" && !subIds.has(ed.from)) {
            subIds.add(ed.from);
            contextParentIds.add(ed.from);
          }
        }
        partialSubgraphIds = subIds;
        // 通过临时流程变量传递上游上下文，避免把复杂对象直接注入 string 类型参数导致 schema 校验失败
        const resumeContextVar = "__wirek_resume_context";
        runPayload = {
          ...payload,
          vars: {
            ...(payload.vars || {}),
            [resumeContextVar]: prevCtx,
          },
          nodes: (payload.nodes || [])
            .filter((n: any) => subIds.has(n.id))
            .map((n: any) => {
              if (n.id === targetId) {
                return {
                  ...n,
                  params: {
                    ...(n.params || {}),
                    prompt: overrideOpts.prompt,
                    context: resumeContextVar,
                  },
                };
              }
              if (contextParentIds.has(n.id)) {
                const resumedSid =
                  prevCtx && typeof prevCtx === "object"
                    ? String((prevCtx as any).session_id || "")
                    : "";
                return {
                  ...n,
                  params: {
                    ...(n.params || {}),
                    ...(resumedSid ? { session_id: resumedSid } : {}),
                    persist: true,
                  },
                };
              }
              return n;
            }),
          edges: (payload.edges || []).filter(
            (ed: any) =>
              subIds.has(ed.from) &&
              subIds.has(ed.to) &&
              (ed.to !== targetId || contextParentIds.has(ed.from))
          ),
        };
        setNodes((nds) =>
          nds.map((n) => (subIds.has(n.id) ? { ...n, data: { ...n.data, status: "idle" } } : n))
        );
        showToast("续聊运行中（不修改画布模板）...");
      } else {
        // 无状态节点 / 首次临时指令：克隆内存副本临时覆盖 prompt，不保存 YAML、不改画布状态
        runPayload = {
          ...payload,
          nodes: (payload.nodes || []).map((n: any) =>
            n.id === targetId
              ? {
                  ...n,
                  params: {
                    ...(n.params || {}),
                    prompt: overrideOpts.prompt,
                  },
                }
              : n
          ),
        };
        setNodeOutputs({});
        setEdgeCallCounts({});
        setNodes((nds) => nds.map((n) => ({ ...n, data: { ...n.data, status: "idle" } })));
        showToast("临时指令运行中（不修改画布模板）...");
      }
    } else {
      setNodeOutputs({});
      setEdgeCallCounts({});
      setNodes((nds) => nds.map((n) => ({ ...n, data: { ...n.data, status: "idle" } })));
    }

    try {
      if (!overrideOpts) {
        lastSelfSaveAtRef.current = Date.now();
        await api.saveFlow(projectId, payload);
      }
      const effectiveEnv = activeEnv || payload.default_env || "";
      const res = await api.startJob(projectId, runPayload, effectiveEnv);
      const jobId = res.job_id;
      activeJobIdRef.current = jobId;

      if (cancelRequestedRef.current) {
        try {
          await api.cancelJob(jobId);
        } catch {
          // ignore
        }
      }

      let job: any = null;
      let lastPromptId = "";
      let eventCursor = 0;
      const liveStreams: Record<string, any> = {};
      if (overrideOpts && preservedContext) {
        liveStreams[overrideOpts.nodeId] = {
          harness: "agent",
          text: "",
          thinking: [] as string[],
          actions: [] as any[],
          trace: [] as any[],
          streaming: true,
          context: preservedContext,
          session_id: preservedSessionId || preservedContext.session_id || "",
        };
      }
      const liveNodeStatuses = new Map<string, "running" | "ok" | "error">();
      const liveNodeOutputs: Record<string, any> = {};
      while (true) {
        await new Promise((r) => setTimeout(r, 200));
        job = await api.getJob(jobId, eventCursor);
        const newEvents: any[] = Array.isArray(job?.events) ? job.events : [];
        if (typeof job?.next_event_index === "number") {
          eventCursor = job.next_event_index;
        } else {
          eventCursor += newEvents.length;
        }
        if (newEvents.length > 0) {
          const statusUpdates = new Map<string, "running" | "ok" | "error">();
          const activityUpdates: Record<string, string> = {};
          const callCountDeltas: Record<string, number> = {};
          const newlyPulsed: string[] = [];
          let streamDirty = false;
          for (const ev of newEvents) {
            const nid = String(ev?.node_id || "");
            if (!nid) continue;
            if (ev.phase === "start") {
              statusUpdates.set(nid, "running");
              liveNodeStatuses.set(nid, "running");
              const lbl = String(ev.label || ev.action || "").trim();
              activityUpdates[nid] = lbl ? `执行 ${lbl}...` : "准备执行...";
              callCountDeltas[nid] = (callCountDeltas[nid] || 0) + 1;
              newlyPulsed.push(nid);
            } else if (ev.phase === "end") {
              const endSt: "ok" | "error" = ev.ok === false ? "error" : "ok";
              statusUpdates.set(nid, endSt);
              liveNodeStatuses.set(nid, endSt);
              activityUpdates[nid] = "";
              liveNodeOutputs[nid] = {
                node_id: nid,
                action: ev.action,
                label: ev.label,
                ok: ev.ok !== false,
                duration_ms: ev.duration_ms,
                actual: ev.actual,
              };
              if (liveStreams[nid]) {
                liveStreams[nid] = { ...liveStreams[nid], streaming: false };
                streamDirty = true;
              }
            } else if (ev.phase === "stream") {
              statusUpdates.set(nid, "running");
              liveNodeStatuses.set(nid, "running");
              const cur = liveStreams[nid] || {
                harness: String(ev.harness || "agent"),
                text: "",
                thinking: [] as string[],
                actions: [] as any[],
                trace: [] as any[],
                streaming: true,
              };
              const next = {
                ...cur,
                harness: String(ev.harness || cur.harness || "agent"),
                thinking: [...cur.thinking],
                actions: [...cur.actions],
                trace: [...cur.trace],
                streaming: true,
              };
              const et = String(ev.event || "");
              const turnNum = typeof ev.turn === "number" && ev.turn > 0 ? ev.turn : 0;
              const turnPrefix = turnNum > 0 ? `第 ${turnNum} 轮 · ` : "";
              if (et === "thinking" && ev.text) {
                next.thinking.push(String(ev.text));
                next.trace.push({ type: "thinking", text: String(ev.text) });
                activityUpdates[nid] = `${turnPrefix}正在思考...`;
              } else if (et === "action_start") {
                const toolName = String(ev.tool || "tool");
                activityUpdates[nid] = `${turnPrefix}调用 ${toolName}`;
                const act = {
                  id: String(ev.id || `act_${next.actions.length + 1}`),
                  tool: toolName,
                  status: "running",
                  input: ev.input,
                  output: "",
                  is_error: false,
                };
                next.actions.push(act);
                next.trace.push({ type: "action", action: act });
              } else if (et === "action_end") {
                activityUpdates[nid] = `${turnPrefix}处理返回结果...`;
                const tid = String(ev.id || "");
                let matched = false;
                for (let i = next.actions.length - 1; i >= 0; i--) {
                  if ((tid && next.actions[i].id === tid) || (!tid && next.actions[i].status === "running")) {
                    const updated = {
                      ...next.actions[i],
                      status: ev.ok === false ? "error" : "done",
                      is_error: ev.ok === false,
                      output: ev.output ?? next.actions[i].output,
                    };
                    next.actions[i] = updated;
                    for (let j = next.trace.length - 1; j >= 0; j--) {
                      if (next.trace[j].type === "action" && next.trace[j].action?.id === updated.id) {
                        next.trace[j] = { type: "action", action: updated };
                        break;
                      }
                    }
                    matched = true;
                    break;
                  }
                }
                if (!matched) {
                  const act = {
                    id: tid || `act_${next.actions.length + 1}`,
                    tool: String(ev.tool || "tool"),
                    status: ev.ok === false ? "error" : "done",
                    is_error: ev.ok === false,
                    output: ev.output ?? "",
                  };
                  next.actions.push(act);
                  next.trace.push({ type: "action", action: act });
                }
              } else if ((et === "text" || et === "delta") && ev.text) {
                next.text = `${next.text}${String(ev.text)}`;
                activityUpdates[nid] = `${turnPrefix}生成回复中...`;
              }
              liveStreams[nid] = next;
              streamDirty = true;
            }
          }
          if (statusUpdates.size > 0) {
            setNodes((nds) =>
              nds.map((n) => {
                const nextStatus = statusUpdates.get(n.id);
                return nextStatus ? { ...n, data: { ...n.data, status: nextStatus } } : n;
              })
            );
          }
          if (Object.keys(activityUpdates).length > 0) {
            setNodeLiveActivity((prev) => {
              const next = { ...prev };
              for (const [k, v] of Object.entries(activityUpdates)) {
                if (v) next[k] = v;
                else delete next[k];
              }
              return next;
            });
          }
          if (Object.keys(callCountDeltas).length > 0) {
            setEdgeCallCounts((prev) => {
              const next = { ...prev };
              for (const [k, delta] of Object.entries(callCountDeltas)) {
                next[k] = (next[k] || 0) + delta;
              }
              return next;
            });
          }
          if (newlyPulsed.length > 0) {
            const stamp = Date.now();
            setPulsedTargets((prev) => {
              const next = { ...prev };
              for (const tid of newlyPulsed) next[tid] = stamp;
              return next;
            });
            window.setTimeout(() => {
              setPulsedTargets((prev) => {
                let changed = false;
                const next = { ...prev };
                for (const tid of newlyPulsed) {
                  if (next[tid] === stamp) {
                    delete next[tid];
                    changed = true;
                  }
                }
                return changed ? next : prev;
              });
            }, 850);
          }
          if (streamDirty) {
            setNodeOutputs((prev) => {
              const merged = { ...prev };
              for (const [nid, streamVal] of Object.entries(liveStreams)) {
                merged[nid] = {
                  ...(merged[nid] || {}),
                  node_id: nid,
                  ok: true,
                  streaming: streamVal.streaming,
                  actual: streamVal,
                };
              }
              return merged;
            });
          }
        }
        const st = String(job?.status || "");
        if (st === "waiting_input" && job?.pending_input) {
          const pi = job.pending_input;
          const pid = String(pi.prompt_id || "");
          if (pid && pid !== lastPromptId) {
            lastPromptId = pid;
            const opts = Array.isArray(pi.options) ? pi.options : [];
            setDecisionChoice(opts.length > 0 ? String(opts[0].value ?? "") : "");
            setDecisionComment("");
            setDecisionSubmitting(false);
            if (pi.node_id) {
              setNodeLiveActivity((prev) => ({
                ...prev,
                [String(pi.node_id)]: "等待人工审批...",
              }));
            }
            setPendingDecision({
              jobId,
              prompt_id: pid,
              node_id: String(pi.node_id || ""),
              title: String(pi.title || "需要人工决策"),
              message: String(pi.message || ""),
              options: opts,
              allow_input: pi.allow_input !== false,
              input_placeholder: String(pi.input_placeholder || "可选：输入补充意见或修改要求..."),
              confirm_label: String(pi.confirm_label || "确认继续"),
              reject_label: String(pi.reject_label || "驳回 / 打回"),
            });
          }
          continue;
        }
        if (lastPromptId) {
          lastPromptId = "";
          setPendingDecision(null);
        }
        if (st && !["queued", "running", "waiting_input"].includes(st)) break;
      }

      const result = job?.result || {};
      const steps: any[] = result.steps || [];
      const stepStatus = new Map<string, "ok" | "error">();
      const outputsByNode: Record<string, any> = {};
      steps.forEach((st) => {
        const sid = st.node_id || st.id;
        if (sid) {
          stepStatus.set(sid, (st.ok ?? true) ? "ok" : "error");
          outputsByNode[sid] = st;
        }
      });
      const hydratedOutputs = await hydrateContextOutputs(projectId, outputsByNode, {
        ...liveNodeOutputs,
        ...outputsByNode,
      });
      if (partialSubgraphIds) {
        setNodeOutputs((prev) => ({ ...prev, ...liveNodeOutputs, ...hydratedOutputs }));
      } else {
        setNodeOutputs({ ...liveNodeOutputs, ...hydratedOutputs });
      }

      const wasCancelled = job?.status === "cancelled" || job?.status === "canceled" || cancelRequestedRef.current;
      setNodes((nds) =>
        nds.map((n) => {
          if (partialSubgraphIds && !partialSubgraphIds.has(n.id)) return n;
          return {
            ...n,
            data: {
              ...n.data,
              status:
                stepStatus.get(n.id) ||
                (wasCancelled ? "idle" : liveNodeStatuses.get(n.id) || "idle"),
            },
          };
        })
      );

      const summary = result.summary || {};
      const isOk = !wasCancelled && Boolean(summary.ok ?? result.ok ?? job?.status === "completed");
      showToast(
        wasCancelled
          ? "已停止运行"
          : isOk
            ? "运行完成（双击节点查看输出）"
            : "运行失败（双击节点查看报错）"
      );
      onRunOutput({
        flow_id: flowId,
        flow_name: payload.name,
        ok: isOk,
        exec_status: wasCancelled ? "cancelled" : summary.exec_status || result.exec_status || job?.status,
        duration_ms: summary.duration_ms ?? result.duration_ms ?? job?.duration_ms,
        finished_at: new Date().toLocaleTimeString(),
        error: wasCancelled ? "用户已停止运行" : job?.error || result.error || "",
        steps,
      });
    } catch (err: any) {
      setNodes((nds) => nds.map((n) => ({ ...n, data: { ...n.data, status: "error" } })));
      showToast(`运行异常: ${err.message || String(err)}`);
      onRunOutput({
        flow_id: flowId,
        flow_name: flowId,
        ok: false,
        finished_at: new Date().toLocaleTimeString(),
        error: err.message || String(err),
        steps: [],
      });
    } finally {
      activeJobIdRef.current = null;
      cancelRequestedRef.current = false;
      setPendingDecision(null);
      setDecisionSubmitting(false);
      setNodeLiveActivity({});
      setPulsedTargets({});
      setCancelling(false);
      setRunning(false);
    }
  };

  useEffect(() => {
    if (!flowSettingsOpen || !projectId) return;
    api
      .listDataFiles(projectId)
      .then((files) => setDataFiles(files || []))
      .catch(() => setDataFiles([]));
  }, [flowSettingsOpen, projectId, flowDoc?.mode]);

  useEffect(() => {
    const mode = flowDoc?.mode || "once";
    const dsPath = String(flowDoc?.dataset_file || "").trim();
    if (!flowSettingsOpen || mode !== "dataset" || !dsPath || !projectId) {
      setDataPreview(null);
      setDataPreviewError("");
      setDataPreviewLoading(false);
      return;
    }
    let cancelled = false;
    setDataPreviewLoading(true);
    setDataPreviewError("");
    const timer = setTimeout(() => {
      api
        .previewDataFile(projectId, dsPath)
        .then((res) => {
          if (!cancelled) {
            setDataPreview(res);
            setDataPreviewError("");
          }
        })
        .catch((err: any) => {
          if (!cancelled) {
            setDataPreview(null);
            setDataPreviewError(err?.message || "无法预览该数据文件");
          }
        })
        .finally(() => {
          if (!cancelled) setDataPreviewLoading(false);
        });
    }, 300);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [flowSettingsOpen, flowDoc?.mode, flowDoc?.dataset_file, projectId]);

  // Customizable global keyboard shortcuts
  const saveRef = useRef(handleSave);
  saveRef.current = handleSave;
  const runRef = useRef(handleRun);
  runRef.current = handleRun;
  const cancelRunRef = useRef(handleCancelRun);
  cancelRunRef.current = handleCancelRun;
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setInspectedNodeId(null);
        setFlowSettingsOpen(false);
        setPaletteOpen(false);
        setNodeCtxMenu(null);
        return;
      }
      if (matchesShortcut(e, shortcuts.save)) {
        e.preventDefault();
        saveRef.current();
        return;
      }
      if (matchesShortcut(e, shortcuts.runFlow)) {
        e.preventDefault();
        runRef.current();
        return;
      }
      if (matchesShortcut(e, shortcuts.stopRun)) {
        e.preventDefault();
        cancelRunRef.current();
        return;
      }
      const tag = (e.target as HTMLElement | null)?.tagName;
      const isEditable =
        tag === "INPUT" ||
        tag === "TEXTAREA" ||
        tag === "SELECT" ||
        Boolean((e.target as HTMLElement | null)?.closest?.(".cm-editor"));
      if (isEditable) return;

      if (matchesShortcut(e, shortcuts.flowSettings)) {
        e.preventDefault();
        setFlowSettingsOpen((v) => !v);
        setPaletteOpen(false);
        setNodeCtxMenu(null);
        return;
      }
      if (matchesShortcut(e, shortcuts.quickAdd)) {
        e.preventDefault();
        const pt = lastMouseRef.current;
        openQuickAddPalette(pt?.clientX, pt?.clientY);
        return;
      }
      if (matchesShortcut(e, shortcuts.undo)) {
        e.preventDefault();
        handleUndo();
        return;
      }
      if (matchesShortcut(e, shortcuts.redo)) {
        e.preventDefault();
        handleRedo();
        return;
      }
      if (matchesShortcut(e, shortcuts.flipHorizontal)) {
        e.preventDefault();
        handleFlip("x");
        return;
      }
      if (matchesShortcut(e, shortcuts.flipVertical)) {
        e.preventDefault();
        handleFlip("y");
        return;
      }
      if (matchesShortcut(e, shortcuts.flipCanvasHorizontal)) {
        e.preventDefault();
        handleFlipCanvas("x");
        return;
      }
      if (matchesShortcut(e, shortcuts.flipCanvasVertical)) {
        e.preventDefault();
        handleFlipCanvas("y");
        return;
      }
      if (matchesShortcut(e, shortcuts.autoLayout)) {
        e.preventDefault();
        handleAutoLayout();
        return;
      }
      if (matchesShortcut(e, shortcuts.duplicateNode)) {
        e.preventDefault();
        const targetId = selectedNodeId || selectedNodeIds[0];
        if (targetId) duplicateNodeById(targetId);
        return;
      }
      if (matchesShortcut(e, shortcuts.fitView)) {
        e.preventDefault();
        fitView({ padding: 0.25, duration: 220 });
        return;
      }
      if (matchesShortcut(e, shortcuts.deleteNode) || e.key === "Backspace" || e.key === "Delete") {
        if (selectedNodeId) {
          e.preventDefault();
          deleteNodeById(selectedNodeId);
        } else if (selectedEdgeId) {
          e.preventDefault();
          deleteEdgeById(selectedEdgeId);
        }
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [
    shortcuts,
    handleUndo,
    handleRedo,
    handleFlip,
    handleFlipCanvas,
    handleAutoLayout,
    duplicateNodeById,
    fitView,
    openQuickAddPalette,
    selectedNodeId,
    selectedNodeIds,
    selectedEdgeId,
    deleteNodeById,
    deleteEdgeById,
  ]);

  const inspectedNode = useMemo(
    () => nodes.find((n) => n.id === inspectedNodeId) || null,
    [nodes, inspectedNodeId]
  );

  const ctxMenuNode = useMemo(
    () => (nodeCtxMenu ? nodes.find((n) => n.id === nodeCtxMenu.nodeId) || null : null),
    [nodes, nodeCtxMenu]
  );

  const inspectedMeta = inspectedNode ? atomMap.get(inspectedNode.data.action) : undefined;
  const inspectedStepOutput = inspectedNode ? nodeOutputs[inspectedNode.id] : undefined;

  const updateInspectedNode = (patch: Partial<FlowNodeData>) => {
    if (!inspectedNodeId) return;
    setDirty(true);
    setNodes((nds) =>
      nds.map((n) => (n.id === inspectedNodeId ? { ...n, data: { ...n.data, ...patch } } : n))
    );
  };

  const updateInspectedParam = (key: string, value: any) => {
    if (!inspectedNode) return;
    updateInspectedNode({
      params: { ...(inspectedNode.data.params || {}), [key]: value },
    });
  };

  const callableFlows = useMemo(
    () => allFlows.filter((f) => f.id !== flowId),
    [allFlows, flowId]
  );

  const filteredAtoms = useMemo(() => {
    const q = paletteQuery.trim().toLowerCase();
    return atoms.filter((a) => {
      if (!a.enabled) return false;
      if (!q) return true;
      return `${a.action} ${a.label} ${a.group} ${a.description || ""}`.toLowerCase().includes(q);
    });
  }, [atoms, paletteQuery]);

  const filteredCallableFlows = useMemo(() => {
    const q = paletteQuery.trim().toLowerCase();
    if (!q) return callableFlows;
    return callableFlows.filter((f) => f.id.toLowerCase().includes(q));
  }, [callableFlows, paletteQuery]);

  const paletteEntries: PaletteEntry[] = useMemo(
    () => [
      ...filteredCallableFlows.map((f) => ({
        kind: "subflow" as const,
        key: `sub:${f.id}`,
        flow: f,
      })),
      ...filteredAtoms.slice(0, 40).map((a) => ({
        kind: "atom" as const,
        key: `atom:${a.action}`,
        atom: a,
      })),
    ],
    [filteredCallableFlows, filteredAtoms]
  );

  useEffect(() => {
    setPaletteActiveIdx(0);
  }, [paletteQuery, paletteOpen]);

  const pickPaletteEntry = (entry: PaletteEntry) => {
    const pos = paletteInsertFlowPos || undefined;
    if (entry.kind === "subflow") {
      addSubflowNode(entry.flow, pos);
      setPaletteOpen(false);
    } else {
      addActionNode(entry.atom, pos);
    }
  };

  const popoverWidth = popoverExpanded ? 740 : showOutputCol ? 580 : 328;

  return (
    <div className="flex-1 min-h-0 flex overflow-hidden">
      {/* Full-Width Pure Canvas */}
      <div
        ref={canvasWrapRef}
        className="flex-1 relative bg-zinc-50/50 overflow-hidden"
        onMouseMove={(e) => {
          lastMouseRef.current = { clientX: e.clientX, clientY: e.clientY };
        }}
        onDoubleClick={(e) => {
          // Double-click blank canvas to open quick-add palette right at cursor
          const target = e.target as HTMLElement | null;
          if (target?.classList?.contains("react-flow__pane")) {
            openQuickAddPalette(e.clientX, e.clientY);
          }
        }}
        onDragOver={onDragOver}
        onDrop={onDrop}
      >
        {/* Floating Top-Left Toolbar */}
        <div className="absolute top-3 left-3 z-10 flex items-center gap-2">
          <button
            type="button"
            onClick={() => {
              if (paletteOpen) {
                setPaletteOpen(false);
              } else {
                setPalettePos({ x: 12, y: 54 });
                setPaletteInsertFlowPos(null);
                setPaletteQuery("");
                setPaletteActiveIdx(0);
                setPaletteOpen(true);
                setFlowSettingsOpen(false);
              }
            }}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-white border border-zinc-200 shadow-sm text-xs font-medium text-zinc-700 hover:bg-zinc-50"
          >
            <Plus className="w-3.5 h-3.5 text-indigo-600" />
            添加积木 / 子流程
            <kbd className="ml-1 px-1.5 py-0.5 rounded bg-zinc-100 border border-zinc-200/80 text-[10px] font-mono text-zinc-500">
              {formatShortcut(shortcuts.quickAdd)}
            </kbd>
          </button>
          <div className="inline-flex items-center rounded-lg bg-white border border-zinc-200 shadow-sm overflow-hidden">
            <button
              type="button"
              disabled={past.length === 0}
              onClick={handleUndo}
              title={`撤销 (${formatShortcut(shortcuts.undo)})`}
              className="p-1.5 text-zinc-600 hover:bg-zinc-50 disabled:opacity-30"
            >
              <Undo2 className="w-3.5 h-3.5" />
            </button>
            <button
              type="button"
              disabled={future.length === 0}
              onClick={handleRedo}
              title={`重做 (${formatShortcut(shortcuts.redo)})`}
              className="p-1.5 text-zinc-600 hover:bg-zinc-50 border-l border-zinc-200 disabled:opacity-30"
            >
              <Redo2 className="w-3.5 h-3.5" />
            </button>
            <button
              type="button"
              disabled={nodes.length === 0}
              onClick={handleAutoLayout}
              title={`自动整理布局 (${formatShortcut(shortcuts.autoLayout)})`}
              className="p-1.5 text-zinc-600 hover:bg-zinc-50 border-l border-zinc-200 disabled:opacity-30"
            >
              <LayoutGrid className="w-3.5 h-3.5" />
            </button>
            <button
              type="button"
              disabled={nodes.length === 0}
              onClick={() => handleFlipCanvas("x")}
              title={`${canvasFlipX ? "水平翻转画布（当前：从右到左，点击恢复从左到右）" : "水平翻转画布（当前：从左到右，点击切换为从右到左）"} (${formatShortcut(shortcuts.flipCanvasHorizontal)})`}
              className={`p-1.5 border-l border-zinc-200 disabled:opacity-30 ${
                canvasFlipX ? "bg-indigo-50 text-indigo-600" : "text-zinc-600 hover:bg-zinc-50"
              }`}
            >
              <FlipHorizontal2 className="w-3.5 h-3.5" />
            </button>
            <button
              type="button"
              disabled={nodes.length === 0}
              onClick={() => handleFlipCanvas("y")}
              title={`${canvasFlipY ? "垂直翻转画布（当前：能力/钩子端口在底部，点击恢复）" : "垂直翻转画布（当前：能力/钩子端口在顶部，点击镜像到底部）"} (${formatShortcut(shortcuts.flipCanvasVertical)})`}
              className={`p-1.5 border-l border-zinc-200 disabled:opacity-30 ${
                canvasFlipY ? "bg-indigo-50 text-indigo-600" : "text-zinc-600 hover:bg-zinc-50"
              }`}
            >
              <FlipVertical2 className="w-3.5 h-3.5" />
            </button>
          </div>

          {/* Clickable Flow Settings Pill (shows flow mode + dataset/repeat + default_env) */}
          {(() => {
            const curMode = String(flowDoc?.mode || "once");
            const dsPath = String(flowDoc?.dataset_file || "").trim();
            const dsBase = dsPath ? dsPath.split(/[\\/]/).pop() || dsPath : "";
            const repCount = Math.max(1, Number(flowDoc?.repeat?.count ?? 1) || 1);
            const modeBadge =
              curMode === "dataset"
                ? {
                    text: dsBase ? `dataset · ${dsBase}` : `dataset${Array.isArray(flowDoc?.dataset) ? ` (${flowDoc.dataset.length})` : ""}`,
                    cls: flowSettingsOpen
                      ? "bg-sky-500/25 text-sky-100"
                      : "bg-sky-50 text-sky-700 border border-sky-200/80",
                  }
                : curMode === "repeat"
                ? {
                    text: `repeat ×${repCount}`,
                    cls: flowSettingsOpen
                      ? "bg-amber-500/25 text-amber-100"
                      : "bg-amber-50 text-amber-700 border border-amber-200/80",
                  }
                : {
                    text: "once",
                    cls: flowSettingsOpen
                      ? "bg-zinc-700 text-zinc-200"
                      : "bg-zinc-100 text-zinc-600 border border-zinc-200/80",
                  };
            return (
              <button
                type="button"
                onClick={() => {
                  setFlowSettingsOpen((v) => !v);
                  setPaletteOpen(false);
                  setNodeCtxMenu(null);
                }}
                title={
                  curMode === "dataset" && dsPath
                    ? `运行模式: dataset (${dsPath}) · 点击修改流程设置`
                    : `运行模式: ${curMode} · 点击编辑流程模式、数据表、默认环境与初始变量`
                }
                className={`inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg border shadow-sm text-[11px] font-mono transition-colors max-w-[420px] ${
                  flowSettingsOpen
                    ? "bg-zinc-900 text-white border-zinc-900"
                    : "bg-white/95 border-zinc-200/90 text-zinc-600 hover:bg-zinc-50"
                }`}
              >
                <SlidersHorizontal className="w-3 h-3 opacity-75 shrink-0" />
                <span className="truncate">flows/{flowId}.yaml</span>
                <span className={`px-1.5 py-0.5 rounded text-[10px] shrink-0 max-w-[180px] truncate ${modeBadge.cls}`}>
                  {modeBadge.text}
                </span>
                {flowDoc?.default_env && (
                  <span className="px-1.5 py-0.5 rounded bg-emerald-50 text-emerald-700 text-[10px] shrink-0">
                    {flowDoc.default_env}
                  </span>
                )}
              </button>
            );
          })()}
        </div>

        {/* Floating Top-Right Actions */}
        <div className="absolute top-3 right-3 z-10 flex items-center gap-2">
          {toast && (
            <span className="px-2.5 py-1 rounded-lg bg-zinc-900 text-white text-xs shadow">
              {toast}
            </span>
          )}
          {environments.length > 0 && (
            <Select
              value={activeEnv}
              onChange={onSelectEnv}
              title="选择本次运行环境（优先于流程默认环境）"
              ariaLabel="运行环境"
              options={[
                {
                  value: "",
                  label: flowDoc?.default_env
                    ? `跟随流程 (${flowDoc.default_env})`
                    : "默认环境",
                },
                ...environments.map((ev) => ({
                  value: ev.name,
                  label: `env: ${ev.name}`,
                })),
              ]}
              className="px-2.5 py-1.5 rounded-lg bg-white border border-zinc-200 shadow-sm text-xs font-mono text-zinc-700 transition-colors hover:border-zinc-300 focus:outline-none focus:ring-2 focus:ring-indigo-500/20 focus:border-indigo-400"
            />
          )}
          {pinnedNodeIds.length > 0 && (
            <button
              type="button"
              onClick={() => setPinnedDockOpen((v) => !v)}
              title="展开/收起固定输出看板（同时查看多个节点波形与数据）"
              className={`inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg border shadow-sm text-xs font-medium transition-colors ${
                pinnedDockOpen
                  ? "bg-indigo-50 text-indigo-700 border-indigo-200"
                  : "bg-white text-zinc-700 border-zinc-200 hover:bg-zinc-50"
              }`}
            >
              <Pin className="w-3.5 h-3.5" />
              <span>固定输出</span>
              <span className="px-1.5 py-0.2 rounded-full bg-indigo-600 text-white text-[10px] font-mono leading-4">
                {pinnedNodeIds.length}
              </span>
            </button>
          )}
          {externalDiskChanged && (
            <button
              type="button"
              onClick={() => {
                setExternalDiskChanged(false);
                setReloadNonce((n) => n + 1);
                showToast("已加载磁盘最新版本");
              }}
              title="磁盘上的流程文件已更新，点击放弃当前未保存改动并同步最新画布"
              className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg bg-amber-50 border border-amber-300 shadow-sm text-xs font-medium text-amber-800 hover:bg-amber-100 transition-colors"
            >
              <span>加载磁盘版本</span>
            </button>
          )}
          <button
            type="button"
            disabled={saving}
            onClick={handleSave}
            title={`保存 (${formatShortcut(shortcuts.save)})`}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-white border border-zinc-200 shadow-sm text-xs font-medium text-zinc-700 hover:bg-zinc-50 disabled:opacity-50"
          >
            <Save className="w-3.5 h-3.5" />
            {saving ? "保存中..." : "保存"}
          </button>
          {running ? (
            <button
              type="button"
              disabled={cancelling}
              onClick={handleCancelRun}
              title={`停止当前运行 (${formatShortcut(shortcuts.stopRun)})`}
              className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-lg bg-rose-600 text-white shadow-sm text-xs font-medium hover:bg-rose-700 disabled:opacity-60"
            >
              <Square className="w-3 h-3 fill-current" />
              {cancelling ? "停止中..." : "停止"}
            </button>
          ) : (
            <button
              type="button"
              onClick={handleRun}
              title={`运行 (${formatShortcut(shortcuts.runFlow)})`}
              className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-lg bg-zinc-900 text-white shadow-sm text-xs font-medium hover:bg-zinc-800"
            >
              <Play className="w-3.5 h-3.5 fill-current" />
              运行
            </button>
          )}
        </div>

        {/* Subtle bottom-center hint */}
        {!inspectedNode && !paletteOpen && !flowSettingsOpen && !nodeCtxMenu && (
          <div className="pointer-events-none absolute bottom-3 left-1/2 -translate-x-1/2 z-10 px-3 py-1 rounded-full bg-white/85 backdrop-blur border border-zinc-200/80 text-[11px] text-zinc-400 shadow-sm">
            双击节点打开属性与输出 · 右键节点更多操作 · 按{" "}
            <span className="font-mono text-zinc-600">{formatShortcut(shortcuts.quickAdd)}</span>{" "}
            或双击空白处添加节点
          </div>
        )}

        {/* Flow Settings Popover */}
        {flowSettingsOpen && (
          <div className="absolute top-14 left-3 z-30 w-88 max-h-[calc(100vh-120px)] overflow-y-auto bg-white border border-zinc-200 rounded-xl shadow-xl p-4 space-y-3">
            <div className="flex items-center justify-between">
              <div className="text-xs font-semibold text-zinc-900">流程设置</div>
              <button
                type="button"
                onClick={() => setFlowSettingsOpen(false)}
                className="p-1 rounded hover:bg-zinc-100 text-zinc-400"
              >
                <X className="w-3.5 h-3.5" />
              </button>
            </div>
            <div className="space-y-1.5">
              <label className="text-[11px] text-zinc-500">启动节点并发上限 (max_workers)</label>
              <div className="flex items-center gap-2">
                <input
                  type="number"
                  min={1}
                  max={16}
                  value={flowDoc?.max_workers ?? 4}
                  onChange={(e) => {
                    const mw = Math.max(1, Math.min(16, parseInt(e.target.value || "4", 10) || 4));
                    setDirty(true);
                    setFlowDoc((d) => (d ? { ...d, max_workers: mw } : d));
                  }}
                  className="w-20 px-2.5 py-1.5 text-xs font-mono border border-zinc-200 bg-white rounded-lg focus:outline-none focus:ring-1 focus:ring-indigo-500"
                />
                <span className="text-[10px] text-zinc-400">范围 1~16 · 已标记启动节点 {startNodeCount} 个</span>
              </div>
              <div className="text-[10px] text-zinc-400 leading-relaxed">
                右键节点选择「设为启动节点」，节点上会显示启动标记；未标记时默认从无上游连线的入口节点顺序执行。多个启动节点会自动并行，超出并发上限会弹窗提示并排队执行。
              </div>
            </div>
            <div className="space-y-1.5">
              <label className="text-[11px] text-zinc-500">运行模式 (mode)</label>
              <div className="grid grid-cols-3 gap-1 p-0.5 rounded-lg bg-zinc-100 border border-zinc-200/80">
                {(
                  [
                    { id: "once", label: "单次 once" },
                    { id: "dataset", label: "数据表 dataset" },
                    { id: "repeat", label: "重复 repeat" },
                  ] as const
                ).map((opt) => {
                  const active = (flowDoc?.mode || "once") === opt.id;
                  return (
                    <button
                      key={opt.id}
                      type="button"
                      onClick={() => {
                        setDirty(true);
                        setFlowDoc((d) => {
                          if (!d) return d;
                          const next: FlowDoc = { ...d, mode: opt.id };
                          if (opt.id === "repeat" && !next.repeat) {
                            next.repeat = { count: 3, interval_ms: 0 };
                          }
                          return next;
                        });
                      }}
                      className={`py-1 px-1.5 rounded-md text-[11px] font-medium transition-colors ${
                        active
                          ? "bg-white text-zinc-900 shadow-sm"
                          : "text-zinc-500 hover:text-zinc-800"
                      }`}
                    >
                      {opt.label}
                    </button>
                  );
                })}
              </div>

              {(flowDoc?.mode || "once") === "dataset" && (
                <div className="pt-1 space-y-1.5">
                  <label className="text-[11px] text-zinc-500">
                    数据表路径 (dataset_file)
                  </label>
                  {dataFiles.length > 0 && (
                    <Select
                      value={dataFiles.some((f) => f.dataset_file === (flowDoc?.dataset_file || "")) ? flowDoc?.dataset_file || "" : ""}
                      onChange={(v) => {
                        if (!v) return;
                        setDirty(true);
                        setFlowDoc((d) => (d ? { ...d, dataset_file: v } : d));
                      }}
                      ariaLabel="选择数据表文件"
                      options={[
                        { value: "", label: "选择项目 data/ 目录下的文件..." },
                        ...dataFiles.map((f) => ({ value: f.dataset_file, label: f.name })),
                      ]}
                      className="w-full px-2 py-1.5 text-[11px] font-mono text-zinc-700 border border-zinc-200 rounded-lg bg-white transition-colors hover:border-zinc-300 focus:outline-none focus:ring-2 focus:ring-sky-500/20 focus:border-sky-400"
                    />
                  )}
                  <input
                    value={flowDoc?.dataset_file || ""}
                    onChange={(e) => {
                      setDirty(true);
                      setFlowDoc((d) => (d ? { ...d, dataset_file: e.target.value } : d));
                    }}
                    placeholder={`如 projects/${projectId}/data/cases.csv`}
                    className="w-full px-2.5 py-1.5 text-[11px] font-mono border border-sky-200 bg-sky-50/30 rounded-md focus:outline-none focus:ring-1 focus:ring-sky-500"
                  />
                  {dataPreviewLoading && (
                    <div className="text-[10.5px] text-zinc-400">正在预览数据表...</div>
                  )}
                  {dataPreviewError && (
                    <div className="text-[10.5px] text-rose-600 bg-rose-50 border border-rose-200/80 rounded px-2 py-1 break-all">
                      {dataPreviewError}
                    </div>
                  )}
                  {dataPreview && !dataPreviewLoading && (
                    <div className="text-[10.5px] text-sky-800 bg-sky-50/80 border border-sky-200/80 rounded-md px-2 py-1.5 space-y-1">
                      <div className="font-medium">
                        共 {dataPreview.total_rows} 行 · {dataPreview.columns.length} 列
                      </div>
                      {dataPreview.columns.length > 0 && (
                        <div className="flex flex-wrap gap-1">
                          {dataPreview.columns.slice(0, 10).map((col) => (
                            <code
                              key={col}
                              className="px-1 py-0.5 rounded bg-white border border-sky-200/70 font-mono text-[10px] text-sky-700"
                            >
                              {`{{${col}}}`}
                            </code>
                          ))}
                          {dataPreview.columns.length > 10 && (
                            <span className="text-[10px] text-sky-500">
                              +{dataPreview.columns.length - 10}
                            </span>
                          )}
                        </div>
                      )}
                    </div>
                  )}
                  <div className="text-[10px] text-zinc-400 leading-relaxed">
                    支持 .csv / .json / .yaml / .xlsx，运行时逐行把列名注入{" "}
                    <code className="font-mono text-zinc-600">{"{{列名}}"}</code>。
                    {!flowDoc?.dataset_file && Array.isArray(flowDoc?.dataset) && flowDoc.dataset.length > 0 && (
                      <span className="text-sky-600">
                        {" "}当前使用内联 dataset（{flowDoc.dataset.length} 行）。
                      </span>
                    )}
                  </div>
                </div>
              )}

              {(flowDoc?.mode || "once") === "repeat" && (
                <div className="pt-1 grid grid-cols-2 gap-2">
                  <div className="space-y-1">
                    <label className="text-[11px] text-zinc-500">重复次数 (count)</label>
                    <input
                      type="number"
                      min={1}
                      value={flowDoc?.repeat?.count ?? 3}
                      onChange={(e) => {
                        const cnt = Math.max(1, parseInt(e.target.value || "1", 10) || 1);
                        setDirty(true);
                        setFlowDoc((d) =>
                          d ? { ...d, repeat: { ...(d.repeat || {}), count: cnt } } : d
                        );
                      }}
                      className="w-full px-2.5 py-1.5 text-xs font-mono border border-amber-200 bg-amber-50/30 rounded-md focus:outline-none focus:ring-1 focus:ring-amber-500"
                    />
                  </div>
                  <div className="space-y-1">
                    <label className="text-[11px] text-zinc-500">间隔 ms (interval_ms)</label>
                    <input
                      type="number"
                      min={0}
                      value={flowDoc?.repeat?.interval_ms ?? 0}
                      onChange={(e) => {
                        const ms = Math.max(0, parseInt(e.target.value || "0", 10) || 0);
                        setDirty(true);
                        setFlowDoc((d) =>
                          d ? { ...d, repeat: { ...(d.repeat || {}), interval_ms: ms } } : d
                        );
                      }}
                      className="w-full px-2.5 py-1.5 text-xs font-mono border border-amber-200 bg-amber-50/30 rounded-md focus:outline-none focus:ring-1 focus:ring-amber-500"
                    />
                  </div>
                </div>
              )}
            </div>
            <div className="space-y-1">
              <label className="text-[11px] text-zinc-500">流程默认环境 (default_env)</label>
              <Select
                value={flowDoc?.default_env || ""}
                onChange={(v) => {
                  setDirty(true);
                  setFlowDoc((d) => (d ? { ...d, default_env: v } : d));
                }}
                ariaLabel="流程默认环境"
                options={[
                  { value: "", label: "不绑定（跟随右上角 / 父流程环境）" },
                  ...environments.map((ev) => ({
                    value: ev.name,
                    label: `${ev.name}.yaml ${ev.description ? `(${ev.description})` : ""}`,
                  })),
                ]}
                className="w-full px-2.5 py-1.5 text-xs font-mono text-zinc-700 border border-zinc-200 rounded-lg bg-white transition-colors hover:border-zinc-300 focus:outline-none focus:ring-2 focus:ring-indigo-500/20 focus:border-indigo-400"
              />
            </div>
            <div className="space-y-1">
              <label className="text-[11px] text-zinc-500">流程说明</label>
              <textarea
                rows={2}
                value={flowDoc?.description || ""}
                onChange={(e) => {
                  setDirty(true);
                  setFlowDoc((d) => (d ? { ...d, description: e.target.value } : d));
                }}
                placeholder="简述该流程的用途或输入输出约定..."
                className="w-full px-2.5 py-1.5 text-xs border border-zinc-200 rounded-md focus:outline-none focus:ring-1 focus:ring-indigo-500 resize-none"
              />
            </div>
            <div className="space-y-1">
              <div className="flex items-center justify-between">
                <label className="text-[11px] text-zinc-500">初始变量 (vars JSON)</label>
                {varsError && <span className="text-[10px] text-rose-500">{varsError}</span>}
              </div>
              <textarea
                rows={4}
                value={varsDraft}
                onChange={(e) => {
                  const raw = e.target.value;
                  setVarsDraft(raw);
                  try {
                    const parsed = raw.trim() ? JSON.parse(raw) : {};
                    if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
                      setVarsError("");
                      setDirty(true);
                      setFlowDoc((d) => (d ? { ...d, vars: parsed } : d));
                    } else {
                      setVarsError("需为 JSON 对象");
                    }
                  } catch {
                    setVarsError("JSON 格式无效");
                  }
                }}
                className="w-full px-2.5 py-1.5 text-[11px] font-mono border border-zinc-200 rounded-md focus:outline-none focus:ring-1 focus:ring-indigo-500"
              />
            </div>
          </div>
        )}

        {/* Cascading Hover Add Menu (添加流程按目录树 / 添加节点按插件) */}
        {paletteOpen && (
          <CascadingAddMenu
            x={palettePos?.x ?? 12}
            y={palettePos?.y ?? 54}
            flipLeft={(palettePos?.x ?? 12) + 520 > (canvasWrapRef.current?.clientWidth ?? 1200)}
            callableFlows={callableFlows}
            interfaces={interfaces}
            atoms={atoms}
            packs={packs}
            scriptActionMap={scriptActionMap}
            onSelectFlow={(f) => {
              addSubflowNode(f, paletteInsertFlowPos || undefined);
              setPaletteOpen(false);
            }}
            onSelectInterface={(ep, col) =>
              addInterfaceNode(ep, col, paletteInsertFlowPos || undefined)
            }
            onSelectAtom={(a) => addActionNode(a, paletteInsertFlowPos || undefined)}
            skills={availableSkills}
            mcpTools={availableMcpTools}
            onSelectSkill={(sk) => {
              const harnessSkillAtom = atoms.find((a) => a.enabled && a.action === "harness.skill");
              if (harnessSkillAtom) {
                addActionNode(harnessSkillAtom, paletteInsertFlowPos || undefined, {
                  label: `Skill: ${sk.name}`,
                  params: { name: sk.name, progressive: true },
                });
                return;
              }
              const targetAtom = atoms.find((a) => a.enabled && a.action === "agent_control.context");
              if (!targetAtom) {
                showToast("请先启用 harness 或 agent_control 插件");
                return;
              }
              addActionNode(targetAtom, paletteInsertFlowPos || undefined, {
                label: `Skill: ${sk.name}`,
                params: { skills: [sk.name] },
              });
            }}
            onSelectMcpTool={(tool) => {
              const harnessMcpAtom = atoms.find((a) => a.enabled && a.action === "harness.mcp");
              if (harnessMcpAtom) {
                addActionNode(harnessMcpAtom, paletteInsertFlowPos || undefined, {
                  label: `MCP: ${tool.name}`,
                  params: { tool: tool.name },
                });
                return;
              }
              const targetAtom = atoms.find((a) => a.enabled && a.action === "agent_control.context");
              if (!targetAtom) {
                showToast("请先启用 harness 或 agent_control 插件");
                return;
              }
              addActionNode(targetAtom, paletteInsertFlowPos || undefined, {
                label: `MCP: ${tool.name}`,
                params: { mcp_tools: [tool.name] },
              });
            }}
            flowMode={String(flowDoc?.mode || "once")}
            flowSettingsShortcut={formatShortcut(shortcuts.flowSettings)}
            onChangeFlowMode={(nextMode) => {
              setDirty(true);
              setFlowDoc((d) => {
                if (!d) return d;
                const next: FlowDoc = { ...d, mode: nextMode };
                if (nextMode === "repeat" && !next.repeat) {
                  next.repeat = { count: 3, interval_ms: 0 };
                }
                return next;
              });
              setPaletteOpen(false);
              if (nextMode === "dataset" || nextMode === "repeat") {
                setFlowSettingsOpen(true);
              } else {
                showToast("已切换为单次执行模式 (once)");
              }
            }}
            onOpenFlowSettings={() => {
              setPaletteOpen(false);
              setFlowSettingsOpen(true);
            }}
            onClose={() => setPaletteOpen(false)}
          />
        )}

        {/* Node Right-Click Context Menu */}
        {nodeCtxMenu && ctxMenuNode && (
          <div
            style={{ left: `${nodeCtxMenu.x}px`, top: `${nodeCtxMenu.y}px` }}
            onClick={(e) => e.stopPropagation()}
            className="absolute z-40 w-56 bg-white border border-zinc-200 rounded-xl shadow-xl py-1.5 text-xs"
          >
            <button
              type="button"
              onClick={() => openNodePopoverNearEvent(ctxMenuNode.id, nodeCtxMenu.anchorRect)}
              className="w-full px-3 py-1.5 text-left text-zinc-800 hover:bg-zinc-100 flex items-center gap-2"
            >
              <SlidersHorizontal className="w-3.5 h-3.5 text-zinc-500" />
              打开属性与输出
            </button>
            <button
              type="button"
              onClick={() => toggleStartNode(ctxMenuNode.id)}
              className={`w-full px-3 py-1.5 text-left hover:bg-zinc-100 flex items-center gap-2 ${
                ctxMenuNode.data.isStart ? "text-emerald-700" : "text-zinc-700"
              }`}
            >
              <Play className={`w-3.5 h-3.5 ${ctxMenuNode.data.isStart ? "text-emerald-600 fill-current" : "text-emerald-600"}`} />
              {ctxMenuNode.data.isStart ? "取消启动节点" : "设为启动节点"}
            </button>
            {ctxMenuNode.data.action === "control.call_flow" && ctxMenuNode.data.params?.flow_id && (
              <button
                type="button"
                onClick={() => {
                  onOpenFlowTab(String(ctxMenuNode.data.params?.flow_id));
                  setNodeCtxMenu(null);
                }}
                className="w-full px-3 py-1.5 text-left text-indigo-700 hover:bg-indigo-50 flex items-center gap-2"
              >
                <ArrowUpRight className="w-3.5 h-3.5" />
                进入子流程定义
              </button>
            )}
            {ctxMenuNode.data.scriptName && (
              <button
                type="button"
                onClick={() => {
                  onOpenScriptTab(String(ctxMenuNode.data.scriptName));
                  setNodeCtxMenu(null);
                }}
                className="w-full px-3 py-1.5 text-left text-amber-800 hover:bg-amber-50 flex items-center gap-2"
              >
                <ArrowUpRight className="w-3.5 h-3.5" />
                查看脚本定义
              </button>
            )}
            <button
              type="button"
              onClick={() => {
                togglePinNode(ctxMenuNode.id);
                setNodeCtxMenu(null);
              }}
              className="w-full px-3 py-1.5 text-left text-zinc-700 hover:bg-zinc-100 flex items-center gap-2"
            >
              {pinnedNodeIds.includes(ctxMenuNode.id) ? (
                <>
                  <PinOff className="w-3.5 h-3.5 text-indigo-500" />
                  取消固定输出
                </>
              ) : (
                <>
                  <Pin className="w-3.5 h-3.5 text-indigo-500" />
                  固定输出到看板
                </>
              )}
            </button>
            <button
              type="button"
              onClick={() => {
                toggleBelowPin(ctxMenuNode.id);
                setNodeCtxMenu(null);
              }}
              className="w-full px-3 py-1.5 text-left text-zinc-700 hover:bg-zinc-100 flex items-center gap-2"
            >
              <Terminal className="w-3.5 h-3.5 text-emerald-600" />
              {pinnedBelowNodeIds.includes(ctxMenuNode.id)
                ? "取消节点下方固定输出"
                : "固定实时输出到节点下方"}
            </button>
            <button
              type="button"
              onClick={() => duplicateNodeById(ctxMenuNode.id)}
              className="w-full px-3 py-1.5 text-left text-zinc-700 hover:bg-zinc-100 flex items-center gap-2"
            >
              <Copy className="w-3.5 h-3.5 text-zinc-400" />
              <span className="flex-1">复制节点</span>
              <kbd className="px-1.5 py-0.5 rounded bg-zinc-100 border border-zinc-200 text-[10px] font-mono text-zinc-500">
                {formatShortcut(shortcuts.duplicateNode)}
              </kbd>
            </button>
            <div className="my-1 border-t border-zinc-100" />
            <button
              type="button"
              onClick={() => {
                handleFlip("x", [ctxMenuNode.id]);
              }}
              className="w-full px-3 py-1.5 text-left text-zinc-700 hover:bg-zinc-100 flex items-center gap-2"
            >
              <FlipHorizontal2 className="w-3.5 h-3.5 text-indigo-500" />
              <span className="flex-1">
                {ctxMenuNode.data.flipX ? "恢复节点水平方向" : "水平镜像翻转节点"}
              </span>
              <kbd className="px-1.5 py-0.5 rounded bg-zinc-100 border border-zinc-200 text-[10px] font-mono text-zinc-500">
                {formatShortcut(shortcuts.flipHorizontal)}
              </kbd>
            </button>
            <button
              type="button"
              onClick={() => {
                handleFlip("y", [ctxMenuNode.id]);
              }}
              className="w-full px-3 py-1.5 text-left text-zinc-700 hover:bg-zinc-100 flex items-center gap-2"
            >
              <FlipVertical2 className="w-3.5 h-3.5 text-indigo-500" />
              <span className="flex-1">
                {ctxMenuNode.data.flipY ? "恢复节点垂直方向" : "垂直镜像翻转节点"}
              </span>
              <kbd className="px-1.5 py-0.5 rounded bg-zinc-100 border border-zinc-200 text-[10px] font-mono text-zinc-500">
                {formatShortcut(shortcuts.flipVertical)}
              </kbd>
            </button>
            <div className="my-1 border-t border-zinc-100" />
            <button
              type="button"
              onClick={() => deleteNodeById(ctxMenuNode.id)}
              className="w-full px-3 py-1.5 text-left text-rose-600 hover:bg-rose-50 flex items-center gap-2"
            >
              <Trash2 className="w-3.5 h-3.5" />
              删除节点
            </button>
          </div>
        )}

        {/* In-Place Floating Node Popover (Parameters + Structured Live Output) */}
        {inspectedNode && (
          <div
            style={{
              left: `${popoverPos.x}px`,
              top: `${popoverPos.y}px`,
              width: `${popoverWidth}px`,
              maxHeight: "calc(100% - 76px)",
            }}
            onClick={(e) => e.stopPropagation()}
            className="absolute z-30 bg-white/98 backdrop-blur border border-zinc-200/90 rounded-2xl shadow-2xl shadow-zinc-900/10 flex flex-col overflow-hidden"
          >
            {/* Draggable Popover Header */}
            <div
              onMouseDown={startPopoverDrag}
              className="px-3.5 py-2.5 bg-zinc-50/90 border-b border-zinc-200/80 flex items-center justify-between gap-2 cursor-move select-none shrink-0"
            >
              <div className="flex items-center gap-2 min-w-0">
                <span
                  className="w-2.5 h-2.5 rounded-full shrink-0"
                  style={{ backgroundColor: inspectedNode.data.color || "#3b82f6" }}
                />
                <div className="min-w-0">
                  <div className="text-xs font-semibold text-zinc-900 truncate">
                    {inspectedNode.data.label || inspectedNode.data.action}
                  </div>
                  <div className="text-[10px] font-mono text-zinc-400 truncate">
                    {inspectedNode.data.action} · #{inspectedNode.id}
                  </div>
                </div>
              </div>

              <div className="flex items-center gap-1 shrink-0">
                <button
                  type="button"
                  title={showOutputCol ? "隐藏内嵌输出栏" : "内嵌显示输出栏"}
                  onClick={() => {
                    setShowOutputCol((v) => !v);
                    if (!showOutputCol && detachedOutputNodeId === inspectedNode.id) {
                      setDetachedOutputNodeId(null);
                    }
                  }}
                  className={`px-2 py-1 rounded-md text-[11px] font-medium inline-flex items-center gap-1 whitespace-nowrap transition-colors ${
                    showOutputCol
                      ? "bg-zinc-200/80 text-zinc-800"
                      : "text-zinc-500 hover:bg-zinc-200/50"
                  }`}
                >
                  <Terminal className="w-3 h-3" />
                  输出
                </button>
                <button
                  type="button"
                  title={
                    detachedOutputNodeId === inspectedNode.id
                      ? "已拆分为独立输出窗（点击合并回属性栏）"
                      : "将输出拆分为右侧独立浮窗，与属性栏解耦"
                  }
                  onClick={() => {
                    if (detachedOutputNodeId === inspectedNode.id) {
                      setDetachedOutputNodeId(null);
                      setShowOutputCol(true);
                    } else {
                      setDetachedOutputNodeId(inspectedNode.id);
                      setShowOutputCol(false);
                    }
                  }}
                  className={`px-2 py-1 rounded-md text-[11px] font-medium inline-flex items-center gap-1 whitespace-nowrap transition-colors ${
                    detachedOutputNodeId === inspectedNode.id
                      ? "bg-violet-100 text-violet-700 border border-violet-200"
                      : "text-zinc-500 hover:bg-zinc-200/50"
                  }`}
                >
                  <Columns2 className="w-3 h-3" />
                  {detachedOutputNodeId === inspectedNode.id ? "合并" : "拆分"}
                </button>
                <button
                  type="button"
                  title={popoverExpanded ? "还原宽度" : "加宽编辑"}
                  onClick={() => setPopoverExpanded((v) => !v)}
                  className="p-1.5 rounded-md text-zinc-400 hover:text-zinc-700 hover:bg-zinc-200/60"
                >
                  {popoverExpanded ? (
                    <Minimize2 className="w-3.5 h-3.5" />
                  ) : (
                    <Maximize2 className="w-3.5 h-3.5" />
                  )}
                </button>
                <button
                  type="button"
                  title="删除节点"
                  onClick={() => deleteNodeById(inspectedNode.id)}
                  className="p-1.5 rounded-md text-zinc-400 hover:text-rose-600 hover:bg-rose-50"
                >
                  <Trash2 className="w-3.5 h-3.5" />
                </button>
                <button
                  type="button"
                  title="关闭 (Esc)"
                  onClick={() => setInspectedNodeId(null)}
                  className="p-1.5 rounded-md text-zinc-400 hover:text-zinc-700 hover:bg-zinc-200/60"
                >
                  <X className="w-3.5 h-3.5" />
                </button>
              </div>
            </div>

            {/* Popover Body: Left Config + Right Structured Node Output */}
            <div className="flex-1 min-h-0 flex overflow-hidden">
              {/* Left Column: Node Config */}
              <div
                className={`${
                  showOutputCol ? "w-[53%] border-r border-zinc-200/80" : "w-full"
                } overflow-y-auto p-3.5 space-y-3`}
              >
                <div className="grid grid-cols-2 gap-2.5">
                  <div className="space-y-1">
                    <label className="text-[11px] font-medium text-zinc-600">节点名称</label>
                    <input
                      value={inspectedNode.data.label || ""}
                      onChange={(e) => updateInspectedNode({ label: e.target.value })}
                      className="w-full px-2 py-1.5 text-xs border border-zinc-200 rounded-md focus:outline-none focus:ring-1 focus:ring-indigo-500"
                    />
                  </div>
                  <div className="space-y-1">
                    <label className="text-[11px] font-medium text-zinc-600">存为变量 (var)</label>
                    <input
                      value={inspectedNode.data.save_as || ""}
                      onChange={(e) => updateInspectedNode({ save_as: e.target.value })}
                      placeholder="例如 result"
                      className="w-full px-2 py-1.5 text-xs font-mono border border-zinc-200 rounded-md focus:outline-none focus:ring-1 focus:ring-indigo-500"
                    />
                  </div>
                </div>

                {/* Subflow specialized controls */}
                {inspectedNode.data.action === "control.call_flow" ? (
                  <div className="space-y-2.5 pt-2 border-t border-zinc-100">
                    {inspectedNode.data.params?.flow_id && (
                      <button
                        type="button"
                        onClick={() => onOpenFlowTab(String(inspectedNode.data.params?.flow_id))}
                        className="w-full inline-flex items-center justify-center gap-1.5 px-3 py-1.5 rounded-lg bg-indigo-600 text-white text-xs font-medium hover:bg-indigo-700 transition-colors"
                      >
                        <ArrowUpRight className="w-3.5 h-3.5" />
                        进入子流程 ({inspectedNode.data.params.flow_id}.yaml)
                      </button>
                    )}

                    <div className="space-y-1">
                      <label className="text-[11px] font-medium text-indigo-700">目标子流程</label>
                      <Select
                        value={String(inspectedNode.data.params?.flow_id || "")}
                        onChange={(fid) => {
                          const found = allFlows.find((f) => f.id === fid);
                          updateInspectedParam("flow_id", fid);
                          if (found) updateInspectedNode({ label: found.id });
                        }}
                        ariaLabel="选择项目子流程"
                        options={[
                          { value: "", label: "-- 选择项目子流程 --" },
                          ...callableFlows.map((f) => ({
                            value: f.id,
                            label: `${f.id}.yaml`,
                          })),
                        ]}
                        className="w-full px-2.5 py-1.5 text-xs font-mono text-zinc-700 border border-indigo-200 bg-indigo-50/30 rounded-lg transition-colors hover:border-indigo-300 focus:outline-none focus:ring-2 focus:ring-indigo-500/20 focus:border-indigo-400"
                      />
                    </div>

                    <div className="space-y-1">
                      <label className="text-[11px] font-medium text-zinc-600">
                        子流程运行环境 (env)
                      </label>
                      <Select
                        value={String(inspectedNode.data.params?.env || "")}
                        onChange={(v) => updateInspectedParam("env", v)}
                        ariaLabel="子流程运行环境"
                        options={[
                          { value: "", label: "继承父流程环境" },
                          ...environments.map((ev) => ({
                            value: ev.name,
                            label: `${ev.name}.yaml ${ev.description ? `(${ev.description})` : ""}`,
                          })),
                        ]}
                        className="w-full px-2.5 py-1.5 text-xs font-mono text-zinc-700 border border-zinc-200 bg-white rounded-lg transition-colors hover:border-zinc-300 focus:outline-none focus:ring-2 focus:ring-indigo-500/20 focus:border-indigo-400"
                      />
                    </div>

                    <label className="flex items-center gap-2 text-xs text-zinc-700 cursor-pointer pt-0.5">
                      <input
                        type="checkbox"
                        checked={Boolean(inspectedNode.data.params?.isolate_vars)}
                        onChange={(e) => updateInspectedParam("isolate_vars", e.target.checked)}
                        className="rounded border-zinc-300 text-indigo-600 focus:ring-indigo-500"
                      />
                      隔离子流程变量作用域 (isolate_vars)
                    </label>
                  </div>
                ) : inspectedNode.data.action === "logic.script" ? (
                  <div className="space-y-1.5 pt-2 border-t border-zinc-100">
                    <div className="flex items-center justify-between">
                      <label className="text-[11px] font-medium text-zinc-600">Python 代码</label>
                      <span className="text-[10px] text-zinc-400 font-mono">ctx / result</span>
                    </div>
                    <div className="border border-zinc-200 rounded-lg overflow-hidden">
                      <CodeEditor
                        value={String(inspectedNode.data.params?.code || "")}
                        onChange={(val) => updateInspectedParam("code", val)}
                        height="220px"
                      />
                    </div>
                  </div>
                ) : (
                  <div className="space-y-2.5 pt-2 border-t border-zinc-100">
                    {inspectedNode.data.scriptName && (
                      <button
                        type="button"
                        onClick={() => onOpenScriptTab(String(inspectedNode.data.scriptName))}
                        className="w-full inline-flex items-center justify-center gap-1.5 px-3 py-1.5 rounded-lg bg-amber-50 border border-amber-200 text-amber-800 text-xs font-medium hover:bg-amber-100 transition-colors"
                      >
                        <ArrowUpRight className="w-3.5 h-3.5" />
                        查看脚本定义 (scripts/{inspectedNode.data.scriptName}.py)
                      </button>
                    )}
                    <div className="text-[11px] font-semibold text-zinc-600">参数配置</div>
                    {(() => {
                      const allProps = Object.entries(inspectedMeta?.params_schema?.properties || {});
                      const nodeParams = inspectedNode.data.params || {};
                      const isFieldVisible = (schema: any) => {
                        const cond = schema?.x_visible_when;
                        if (!cond || typeof cond !== "object") return true;
                        return Object.entries(cond).every(([depKey, depVal]) => {
                          const cur = nodeParams[depKey];
                          if (typeof depVal === "boolean") return Boolean(cur) === depVal;
                          return cur === depVal;
                        });
                      };
                      const visibleProps = allProps.filter(([, s]) => isFieldVisible(s));
                      const primaryProps = visibleProps.filter(([, s]) => !s?.x_advanced);
                      const advancedProps = visibleProps.filter(([, s]) => Boolean(s?.x_advanced));
                      const overriddenCount = advancedProps.filter(([k]) => {
                        const v = nodeParams[k];
                        return v !== undefined && v !== null && v !== "";
                      }).length;
                      const renderParamField = ([k, schema]: [string, any]) => {
                        const val = inspectedNode.data.params?.[k];
                        const type = schema?.type || "string";
                        const isReq = (inspectedMeta?.params_schema?.required || []).includes(k);
                        const hasEnum = Array.isArray(schema?.enum) && schema.enum.length > 0;
                        const xWidget = schema?.x_widget as string | undefined;
                        const isMultiSelectWidget =
                          xWidget === "skills_multiselect" || xWidget === "mcp_tools_multiselect";
                        const isJson = type === "object" || type === "array";
                        const isFlowSelect = xWidget === "flow_select";
                        const isSkillSelect = xWidget === "skill_select";
                        const isMcpSelect = xWidget === "mcp_tool_select";
                        const isActionSelect = xWidget === "action_select";
                        return (
                          <div key={k} className="space-y-1">
                            <label className="text-[11px] text-zinc-600 flex items-center justify-between gap-2">
                              <span className="truncate">
                                {schema?.title || k}
                                {isReq && <span className="text-rose-500 ml-0.5">*</span>}
                              </span>
                              <span className="inline-flex items-center gap-1.5 shrink-0">
                                {k === "prompt" &&
                                  (inspectedNode.data.action === "harness.agent" ||
                                    inspectedNode.data.action === "harness.model") && (
                                    <button
                                      type="button"
                                      title="放大为完整 Agent 对话工作台（查看完整上下文、思考与调用）"
                                      onClick={() => setWorkbenchNodeId(inspectedNode.id)}
                                      className="inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded bg-violet-50 border border-violet-200 text-violet-700 hover:bg-violet-100 text-[10px] font-medium whitespace-nowrap"
                                    >
                                      <Maximize2 className="w-2.5 h-2.5" />
                                      放大对话
                                    </button>
                                  )}
                                <span className="text-[10px] font-mono text-zinc-400">{k}</span>
                              </span>
                            </label>
                            {hasEnum ? (
                              <Select
                                value={String(val ?? "")}
                                onChange={(v) => updateInspectedParam(k, v)}
                                ariaLabel={k}
                                options={[
                                  { value: "", label: "-- 请选择 --" },
                                  ...schema.enum.map((opt: any) => ({
                                    value: String(opt),
                                    label: String(opt),
                                  })),
                                ]}
                                className="w-full px-2 py-1.5 text-xs font-mono text-zinc-700 border border-zinc-200 rounded-lg bg-white transition-colors hover:border-zinc-300 focus:outline-none focus:ring-2 focus:ring-indigo-500/20 focus:border-indigo-400"
                              />
                            ) : isFlowSelect ? (
                              <Select
                                value={String(val || "")}
                                onChange={(v) => updateInspectedParam(k, v)}
                                ariaLabel={k}
                                options={[
                                  { value: "", label: "-- 选择项目子流程 --" },
                                  ...allFlows.map((f) => ({
                                    value: f.id,
                                    label: `${f.id}.yaml`,
                                  })),
                                ]}
                                className="w-full px-2 py-1.5 text-xs font-mono text-zinc-700 border border-zinc-200 rounded-lg bg-white transition-colors hover:border-zinc-300 focus:outline-none focus:ring-2 focus:ring-indigo-500/20 focus:border-indigo-400"
                              />
                            ) : isSkillSelect ? (
                              <Select
                                value={String(val || "")}
                                onChange={(v) => updateInspectedParam(k, v)}
                                ariaLabel={k}
                                options={[
                                  { value: "", label: "-- 选择 Skill --" },
                                  ...availableSkills.map((s) => ({
                                    value: s.name,
                                    label: `${s.name} (${s.pack_id || "core"})`,
                                  })),
                                ]}
                                className="w-full px-2 py-1.5 text-xs font-mono text-zinc-700 border border-zinc-200 rounded-lg bg-white transition-colors hover:border-zinc-300 focus:outline-none focus:ring-2 focus:ring-indigo-500/20 focus:border-indigo-400"
                              />
                            ) : isMcpSelect ? (
                              availableMcpTools.length > 0 ? (
                                <Select
                                  value={String(val || "")}
                                  onChange={(v) => updateInspectedParam(k, v)}
                                  ariaLabel={k}
                                  options={[
                                    { value: "", label: "-- 选择 MCP 工具 --" },
                                    ...availableMcpTools.map((t) => ({
                                      value: t.name,
                                      label: `${t.name} (${t.pack_id || "plugin"})`,
                                    })),
                                  ]}
                                  className="w-full px-2 py-1.5 text-xs font-mono text-zinc-700 border border-zinc-200 rounded-lg bg-white transition-colors hover:border-zinc-300 focus:outline-none focus:ring-2 focus:ring-indigo-500/20 focus:border-indigo-400"
                                />
                              ) : (
                                <input
                                  value={String(val ?? "")}
                                  onChange={(e) => updateInspectedParam(k, e.target.value)}
                                  placeholder="当前无已注册 MCP 工具，可手动输入名称"
                                  className="w-full px-2 py-1.5 text-xs font-mono border border-zinc-200 rounded-md focus:outline-none focus:ring-1 focus:ring-indigo-500"
                                />
                              )
                            ) : isActionSelect ? (
                              <div className="space-y-1">
                                <input
                                  value={
                                    typeof val === "object" && val !== null
                                      ? JSON.stringify(val)
                                      : val ?? ""
                                  }
                                  onChange={(e) => updateInspectedParam(k, e.target.value)}
                                  placeholder="例如 fs.read,fs.edit 或 http.request"
                                  className="w-full px-2 py-1.5 text-xs font-mono border border-zinc-200 rounded-md focus:outline-none focus:ring-1 focus:ring-indigo-500"
                                />
                                <div className="flex flex-wrap gap-1 max-h-24 overflow-y-auto">
                                  {atoms
                                    .filter((a) => a.enabled)
                                    .slice(0, 40)
                                    .map((a) => (
                                      <button
                                        key={a.action}
                                        type="button"
                                        title={`${a.label} · ${a.action}`}
                                        onClick={() => {
                                          const cur = String(val || "")
                                            .split(",")
                                            .map((x) => x.trim())
                                            .filter(Boolean);
                                          if (!cur.includes(a.action)) {
                                            updateInspectedParam(k, [...cur, a.action].join(","));
                                          }
                                        }}
                                        className="px-1.5 py-0.5 rounded border border-zinc-200 bg-zinc-50 text-[10px] font-mono text-zinc-600 hover:border-indigo-300 hover:bg-indigo-50"
                                      >
                                        + {a.action}
                                      </button>
                                    ))}
                                </div>
                              </div>
                            ) : type === "boolean" ? (
                              <label className="flex items-center gap-2 text-xs text-zinc-700">
                                <input
                                  type="checkbox"
                                  checked={Boolean(val)}
                                  onChange={(e) => updateInspectedParam(k, e.target.checked)}
                                />
                                启用
                              </label>
                            ) : type === "number" || type === "integer" ? (
                              <input
                                type="number"
                                value={val ?? ""}
                                onChange={(e) =>
                                  updateInspectedParam(
                                    k,
                                    e.target.value === "" ? "" : Number(e.target.value)
                                  )
                                }
                                className="w-full px-2 py-1.5 text-xs font-mono border border-zinc-200 rounded-md focus:outline-none focus:ring-1 focus:ring-indigo-500"
                              />
                            ) : isMultiSelectWidget ? (
                              (() => {
                                const selected: string[] = Array.isArray(val)
                                  ? val.map((x: any) => String(x)).filter(Boolean)
                                  : typeof val === "string" && val.trim()
                                    ? val.split(",").map((x) => x.trim()).filter(Boolean)
                                    : [];
                                const candidates =
                                  xWidget === "skills_multiselect"
                                    ? availableSkills.map((s) => ({
                                        name: s.name,
                                        badge: s.pack_id || "plugin",
                                        desc: s.description || "",
                                      }))
                                    : availableMcpTools.map((t) => ({
                                        name: t.name,
                                        badge: t.pack_id || "mcp",
                                        desc: t.description || "",
                                      }));
                                const toggleItem = (itemName: string) => {
                                  const next = selected.includes(itemName)
                                    ? selected.filter((s) => s !== itemName)
                                    : [...selected, itemName];
                                  updateInspectedParam(k, next);
                                };
                                const inputKey = `${inspectedNode.id}::${k}`;
                                const customVal = customTagInputs[inputKey] || "";
                                const addCustom = () => {
                                  const trimmed = customVal.trim();
                                  if (!trimmed) return;
                                  if (!selected.includes(trimmed)) {
                                    updateInspectedParam(k, [...selected, trimmed]);
                                  }
                                  setCustomTagInputs((prev) => ({ ...prev, [inputKey]: "" }));
                                };
                                return (
                                  <div className="space-y-1.5 rounded-md border border-zinc-200 bg-zinc-50/60 p-2">
                                    {selected.length > 0 && (
                                      <div className="flex flex-wrap gap-1">
                                        {selected.map((name) => (
                                          <span
                                            key={name}
                                            className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-indigo-100 text-indigo-800 text-[11px] font-mono"
                                          >
                                            {name}
                                            <button
                                              type="button"
                                              onClick={() => toggleItem(name)}
                                              className="text-indigo-500 hover:text-indigo-900"
                                              title="移除"
                                            >
                                              ×
                                            </button>
                                          </span>
                                        ))}
                                      </div>
                                    )}
                                    {candidates.length > 0 ? (
                                      <div className="flex flex-wrap gap-1 max-h-28 overflow-y-auto pt-0.5">
                                        {candidates.map((c) => {
                                          const active = selected.includes(c.name);
                                          return (
                                            <button
                                              key={c.name}
                                              type="button"
                                              title={c.desc || c.name}
                                              onClick={() => toggleItem(c.name)}
                                              className={`inline-flex items-center gap-1 px-1.5 py-0.5 rounded border text-[11px] font-mono transition-colors ${
                                                active
                                                  ? "bg-indigo-600 text-white border-indigo-600"
                                                  : "bg-white text-zinc-700 border-zinc-200 hover:border-indigo-300 hover:bg-indigo-50/40"
                                              }`}
                                            >
                                              <span>{active ? "✓" : "+"}</span>
                                              <span>{c.name}</span>
                                              <span
                                                className={`text-[9px] px-1 rounded ${
                                                  active
                                                    ? "bg-indigo-500/70 text-indigo-100"
                                                    : "bg-zinc-100 text-zinc-400"
                                                }`}
                                              >
                                                {c.badge}
                                              </span>
                                            </button>
                                          );
                                        })}
                                      </div>
                                    ) : (
                                      <div className="text-[10px] text-zinc-400">
                                        {xWidget === "skills_multiselect"
                                          ? "暂无已注册 Skill，可下方手动输入名称"
                                          : "暂无已注册插件 MCP 工具，可下方手动输入名称"}
                                      </div>
                                    )}
                                    <div className="flex items-center gap-1 pt-0.5">
                                      <input
                                        value={customVal}
                                        onChange={(e) =>
                                          setCustomTagInputs((prev) => ({
                                            ...prev,
                                            [inputKey]: e.target.value,
                                          }))
                                        }
                                        onKeyDown={(e) => {
                                          if (e.key === "Enter") {
                                            e.preventDefault();
                                            addCustom();
                                          }
                                        }}
                                        placeholder="手动输入名称后回车添加..."
                                        className="flex-1 px-1.5 py-1 text-[11px] font-mono border border-zinc-200 rounded bg-white focus:outline-none focus:ring-1 focus:ring-indigo-500"
                                      />
                                      <button
                                        type="button"
                                        onClick={addCustom}
                                        className="px-2 py-1 text-[11px] rounded bg-white border border-zinc-200 text-zinc-600 hover:bg-zinc-100"
                                      >
                                        添加
                                      </button>
                                    </div>
                                  </div>
                                );
                              })()
                            ) : isJson ? (
                              <textarea
                                rows={3}
                                value={
                                  typeof val === "object" && val !== null
                                    ? JSON.stringify(val, null, 2)
                                    : val ?? ""
                                }
                                onChange={(e) => {
                                  const raw = e.target.value;
                                  try {
                                    updateInspectedParam(k, JSON.parse(raw));
                                  } catch {
                                    updateInspectedParam(k, raw);
                                  }
                                }}
                                className="w-full px-2 py-1.5 text-[11px] font-mono border border-zinc-200 rounded-md focus:outline-none focus:ring-1 focus:ring-indigo-500"
                              />
                            ) : xWidget === "textarea" ? (
                              <textarea
                                rows={3}
                                value={
                                  typeof val === "object" && val !== null
                                    ? JSON.stringify(val, null, 2)
                                    : val ?? ""
                                }
                                onChange={(e) => updateInspectedParam(k, e.target.value)}
                                className="w-full px-2 py-1.5 text-xs font-mono border border-zinc-200 rounded-md focus:outline-none focus:ring-1 focus:ring-indigo-500 resize-y"
                              />
                            ) : (
                              <input
                                value={
                                  typeof val === "object" && val !== null
                                    ? JSON.stringify(val)
                                    : val ?? ""
                                }
                                onChange={(e) => updateInspectedParam(k, e.target.value)}
                                className="w-full px-2 py-1.5 text-xs font-mono border border-zinc-200 rounded-md focus:outline-none focus:ring-1 focus:ring-indigo-500"
                              />
                            )}
                            {schema?.description && (
                              <div className="text-[10px] text-zinc-400 leading-snug">
                                {schema.description}
                              </div>
                            )}
                          </div>
                        );
                      };
                      if (allProps.length === 0) {
                        return <div className="text-xs text-zinc-400">该积木无需额外参数</div>;
                      }
                      return (
                        <>
                          {primaryProps.map(renderParamField)}
                          {advancedProps.length > 0 && (
                            <div className="pt-1.5 border-t border-zinc-100 space-y-2">
                              <button
                                type="button"
                                onClick={() => setShowAdvancedParams((v) => !v)}
                                className="w-full flex items-center justify-between px-2 py-1.5 rounded-md bg-zinc-50 hover:bg-zinc-100 border border-zinc-200/80 text-[11px] text-zinc-600 transition-colors"
                              >
                                <span className="font-medium">
                                  {showAdvancedParams ? "▾" : "▸"} 高级 / 覆盖环境配置 ({advancedProps.length})
                                </span>
                                {overriddenCount > 0 ? (
                                  <span className="px-1.5 py-0.5 rounded bg-indigo-100 text-indigo-700 text-[10px] font-medium">
                                    已覆盖 {overriddenCount} 项
                                  </span>
                                ) : (
                                  <span className="text-[10px] text-zinc-400">默认继承环境</span>
                                )}
                              </button>
                              {showAdvancedParams && (
                                <div className="space-y-2.5 rounded-lg border border-zinc-200/80 bg-zinc-50/50 p-2.5">
                                  {advancedProps.map(renderParamField)}
                                </div>
                              )}
                            </div>
                          )}
                        </>
                      );
                    })()}
                  </div>
                )}
              </div>

              {/* Right Column: Structured Live Node Output */}
              {showOutputCol && (
                <div className="w-[47%] bg-zinc-50/70 flex flex-col min-h-0 overflow-hidden">
                  <div className="px-3 py-2 border-b border-zinc-200/70 flex items-center justify-between gap-2 shrink-0">
                    <div className="flex items-center gap-2">
                      <div className="flex items-center gap-1.5 text-[11px] font-semibold text-zinc-700">
                        <Terminal className="w-3 h-3 text-zinc-500" />
                        节点输出
                      </div>
                      <button
                        type="button"
                        onClick={() => togglePinNode(inspectedNode.id)}
                        title={
                          pinnedNodeIds.includes(inspectedNode.id)
                            ? "从固定看板移除"
                            : "固定到右侧看板，方便同时对照多个节点输出/波形"
                        }
                        className={`inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] font-medium transition-colors ${
                          pinnedNodeIds.includes(inspectedNode.id)
                            ? "bg-indigo-50 text-indigo-700 border border-indigo-200"
                            : "text-zinc-500 hover:text-zinc-800 hover:bg-zinc-200/60 border border-transparent"
                        }`}
                      >
                        {pinnedNodeIds.includes(inspectedNode.id) ? (
                          <>
                            <PinOff className="w-2.5 h-2.5" />
                            已固定
                          </>
                        ) : (
                          <>
                            <Pin className="w-2.5 h-2.5" />
                            固定
                          </>
                        )}
                      </button>
                    </div>
                    {inspectedStepOutput ? (
                      <div className="flex items-center gap-1.5">
                        <span
                          className={`inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] font-semibold ${
                            (inspectedStepOutput.ok ?? true)
                              ? "bg-emerald-50 text-emerald-700"
                              : "bg-rose-50 text-rose-700"
                          }`}
                        >
                          {(inspectedStepOutput.ok ?? true) ? (
                            <CheckCircle2 className="w-3 h-3" />
                          ) : (
                            <XCircle className="w-3 h-3" />
                          )}
                          {(inspectedStepOutput.ok ?? true)
                            ? "完成"
                            : "失败"}
                        </span>
                        {typeof inspectedStepOutput.duration_ms === "number" && (
                          <span className="inline-flex items-center gap-0.5 text-[10px] font-mono text-zinc-400">
                            <Clock className="w-2.5 h-2.5" />
                            {inspectedStepOutput.duration_ms.toFixed(1)}ms
                          </span>
                        )}
                      </div>
                    ) : (
                      <button
                        type="button"
                        disabled={running}
                        onClick={handleRun}
                        className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-zinc-900 text-white text-[10px] font-medium hover:bg-zinc-800 disabled:opacity-50"
                      >
                        <Play className="w-2.5 h-2.5 fill-current" />
                        运行
                      </button>
                    )}
                  </div>

                  <div className="flex-1 overflow-auto p-3">
                    {!inspectedStepOutput && inspectedNode.data.status === "running" ? (
                      <div className="py-4">
                        <LiveWorkingBanner label="正在执行当前节点，结果将实时更新..." />
                      </div>
                    ) : !inspectedStepOutput ? (
                      <div className="h-full min-h-[160px] flex flex-col items-center justify-center text-center text-[11px] text-zinc-400 gap-2 px-3">
                        <Terminal className="w-5 h-5 text-zinc-300" />
                        <div>尚未运行此流程</div>
                        <div className="text-[10px] text-zinc-400/80">
                          点击「运行」后，此处将以结构化视图展示该节点返回值，悬停可一键复制变量引用
                        </div>
                      </div>
                    ) : (
                      <StructuredOutputView
                        value={inspectedStepOutput.meta?.body_json ?? inspectedStepOutput.actual ?? inspectedStepOutput.output ?? {}}
                        saveAs={inspectedNode.data.save_as}
                        metrics={inspectedStepOutput.metrics}
                        charts={inspectedStepOutput.meta?.charts}
                        attachments={inspectedStepOutput.attachments}
                        meta={inspectedStepOutput.meta}
                        savedFileUrls={inspectedStepOutput.saved_file_urls}
                        error={inspectedStepOutput.error}
                        branch={inspectedStepOutput.branch}
                        tokenPinned={pinnedTokenNodeIds.includes(inspectedNode.id)}
                        onTogglePinToken={() => togglePinTokenNode(inspectedNode.id)}
                        isRunning={inspectedNode.data.status === "running"}
                        nodeLabel={inspectedNode.data.label || inspectedNode.data.action}
                        templatePrompt={String(inspectedNode.data.params?.prompt || "")}
                        onSendFollowUp={(txt) => {
                          handleRun({ nodeId: inspectedNode.id, prompt: txt });
                        }}
                        onResetSession={() => resetNodeSession(inspectedNode.id)}
                        onCopied={(txt) => showToast(`已复制 ${txt.slice(0, 32)}`)}
                      />
                    )}
                  </div>
                </div>
              )}
            </div>
          </div>
        )}

        {/* 通用节点底部堆叠层：状态/Token 徽章 → 固定输出弹窗 → 未来扩展层 */}
        <ViewportPortal>
          {nodes.map((n) => {
            const nid = n.id;
            const internal = nodeLookup?.get?.(nid) as any;
            const pos =
              internal?.internals?.positionAbsolute ||
              internal?.position ||
              n.position;
            const nodeW = Math.max(
              220,
              internal?.measured?.width || n.measured?.width || 240
            );
            const nodeH = Math.max(
              52,
              internal?.measured?.height || n.measured?.height || 72
            );
            const stackItems: Array<{ key: string; order: number; content: React.ReactNode }> = [];
            const st = nodeOutputs[nid];
            const act = st?.meta?.body_json ?? st?.actual ?? st?.output;
            const usage = act && typeof act === "object" && act.usage && typeof act.usage === "object" ? act.usage : null;
            const inTok = usage ? Number(usage.input_tokens ?? usage.prompt_tokens ?? 0) : 0;
            const outTok = usage ? Number(usage.output_tokens ?? usage.completion_tokens ?? 0) : 0;
            const totTok = usage ? Number(usage.total_tokens ?? (inTok + outTok)) : 0;
            const pinnedTokenSummary =
              pinnedTokenNodeIds.includes(nid) && usage && (inTok > 0 || outTok > 0 || totTok > 0)
                ? {
                    input: inTok,
                    output: outTok,
                    total: totTok,
                    turns: typeof act.turns === "number" ? act.turns : undefined,
                  }
                : null;
            if (n.data.status === "running" || pinnedTokenSummary) {
              stackItems.push({
                key: "status-token",
                order: NODE_BOTTOM_ORDER.STATUS,
                content:
                  n.data.status === "running" ? (
                    <span
                      data-node-bottom-slot="true"
                      title={nodeLiveActivity[nid] || "正在工作..."}
                      className="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full bg-blue-50/95 border border-blue-200 text-blue-700 shadow-xs text-[10px] font-medium max-w-[240px]"
                    >
                      <Loader2 className="w-2.5 h-2.5 shrink-0 animate-spin" />
                      <span className="truncate">{nodeLiveActivity[nid] || "正在工作..."}</span>
                    </span>
                  ) : pinnedTokenSummary ? (
                    <button
                      type="button"
                      data-node-bottom-slot="true"
                      title="点击查看节点输出"
                      onClick={(e) => {
                        e.stopPropagation();
                        setDetachedOutputNodeId(nid);
                        if (inspectedNodeId === nid) setShowOutputCol(false);
                      }}
                      className="inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full bg-violet-50/95 border border-violet-200/90 text-violet-800 shadow-xs text-[10px] font-mono hover:bg-violet-100 transition-colors"
                    >
                      <span>↑{pinnedTokenSummary.input ?? 0}</span>
                      <span>↓{pinnedTokenSummary.output ?? 0}</span>
                      <span className="text-violet-300">·</span>
                      <strong className="text-violet-950">{pinnedTokenSummary.total ?? 0} tok</strong>
                      {typeof pinnedTokenSummary.turns === "number" && pinnedTokenSummary.turns > 0 && (
                        <>
                          <span className="text-violet-300">·</span>
                          <span>{pinnedTokenSummary.turns}轮</span>
                        </>
                      )}
                    </button>
                  ) : null,
              });
            }
            if (pinnedBelowNodeIds.includes(nid)) {
              const outStep = nodeOutputs[nid];
              stackItems.push({
                key: "pinned-output",
                order: NODE_BOTTOM_ORDER.PINNED_OUTPUT,
                content: (
                  <div
                    data-below-output={nid}
                    onClick={(e) => e.stopPropagation()}
                    style={{ width: "100%", maxHeight: 240 }}
                    className="nodrag nopan nowheel bg-white/98 border border-emerald-200/90 rounded-xl shadow-xl shadow-zinc-900/10 flex flex-col overflow-hidden"
                  >
                    <div className="px-2.5 py-1.5 bg-emerald-50/70 border-b border-emerald-100 flex items-center justify-between gap-1.5 shrink-0">
                      <div className="flex items-center gap-1 min-w-0">
                        <Terminal className="w-3 h-3 text-emerald-600 shrink-0" />
                        <div className="min-w-0">
                          <div className="text-[11px] font-semibold text-zinc-900 truncate">
                            {n.data.label || n.data.action}
                          </div>
                          <div className="text-[9px] font-mono text-zinc-400 truncate">
                            {n.data.action} · #{nid}
                          </div>
                        </div>
                      </div>
                      <div className="flex items-center gap-1 shrink-0">
                        <button
                          type="button"
                          title="打开该节点属性栏"
                          onClick={() => {
                            setSelectedNodeId(nid);
                            setInspectedNodeId(nid);
                          }}
                          className="px-1 py-0.5 rounded-md text-[10px] text-zinc-500 hover:text-zinc-900 hover:bg-white/80"
                        >
                          属性
                        </button>
                        <button
                          type="button"
                          title="取消节点下方固定"
                          onClick={() => toggleBelowPin(nid)}
                          className="p-1 rounded-md text-zinc-400 hover:text-zinc-700 hover:bg-white/80"
                        >
                          <PinOff className="w-3 h-3" />
                        </button>
                      </div>
                    </div>
                    <div className="flex-1 overflow-auto p-2 bg-zinc-50/50">
                      {!outStep && n.data.status === "running" ? (
                        <div className="py-2">
                          <LiveWorkingBanner label="正在执行当前节点，结果将实时更新..." />
                        </div>
                      ) : !outStep ? (
                        <div className="h-16 flex flex-col items-center justify-center text-center text-[10px] text-zinc-400 gap-1">
                          <Terminal className="w-3.5 h-3.5 text-zinc-300" />
                          <div>尚未运行此节点</div>
                        </div>
                      ) : (
                        <StructuredOutputView
                          value={outStep.meta?.body_json ?? outStep.actual ?? outStep.output ?? {}}
                          saveAs={n.data.save_as}
                          metrics={outStep.metrics}
                          charts={outStep.meta?.charts}
                          attachments={outStep.attachments}
                          meta={outStep.meta}
                          savedFileUrls={outStep.saved_file_urls}
                          error={outStep.error}
                          branch={outStep.branch}
                          tokenPinned={pinnedTokenNodeIds.includes(nid)}
                          onTogglePinToken={() => togglePinTokenNode(nid)}
                          isRunning={n.data.status === "running"}
                          nodeLabel={n.data.label || n.data.action}
                          onCopied={(txt) => showToast(`已复制 ${txt.slice(0, 32)}`)}
                        />
                      )}
                    </div>
                  </div>
                ),
              });
            }
            // 后续新增节点底部浮层只需按 order push 到 stackItems，无需再手算纵向偏移
            return (
              <NodeBottomStack
                key={`node_bottom_stack_${nid}`}
                nodeId={nid}
                x={pos.x}
                y={pos.y}
                width={nodeW}
                height={nodeH}
                items={stackItems}
              />
            );
          })}
        </ViewportPortal>

        {/* Independent Detached Node Output Window (split from Properties) */}
        {detachedOutputNodeId && (() => {
          const outNode = nodes.find((n) => n.id === detachedOutputNodeId);
          if (!outNode) return null;
          const outStep = nodeOutputs[detachedOutputNodeId];
          return (
            <div
              ref={detachedOutputRef}
              data-detached-output="true"
              onClick={(e) => e.stopPropagation()}
              style={{
                width: "440px",
                maxHeight: "calc(100% - 76px)",
                ...(detachedOutputPos
                  ? { left: `${detachedOutputPos.x}px`, top: `${detachedOutputPos.y}px` }
                  : { right: "16px", top: "56px" }),
              }}
              className="absolute z-30 bg-white/98 backdrop-blur-md border border-zinc-200/90 rounded-2xl shadow-2xl flex flex-col overflow-hidden"
            >
              <div
                onMouseDown={startDetachedDrag}
                title="按住标题栏拖动窗口（可上下左右移动）"
                className="px-3.5 py-2.5 bg-zinc-50/90 border-b border-zinc-200/80 flex items-center justify-between gap-2 shrink-0 cursor-move select-none"
              >
                <div className="flex items-center gap-2 min-w-0">
                  <Terminal className="w-3.5 h-3.5 text-violet-600 shrink-0" />
                  <div className="min-w-0">
                    <div className="text-xs font-semibold text-zinc-900 truncate">
                      {outNode.data.label || outNode.data.action} · 节点输出
                    </div>
                    <div className="text-[10px] font-mono text-zinc-400 truncate">
                      {outNode.data.action} · #{outNode.id}
                    </div>
                  </div>
                </div>
                <div className="flex items-center gap-1 shrink-0">
                  {outStep && (
                    <span
                      className={`inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] font-semibold whitespace-nowrap ${
                        (outStep.ok ?? true) ? "bg-emerald-50 text-emerald-700" : "bg-rose-50 text-rose-700"
                      }`}
                    >
                      {(outStep.ok ?? true) ? "完成" : "失败"}
                      {typeof outStep.duration_ms === "number" ? ` · ${outStep.duration_ms.toFixed(1)}ms` : ""}
                    </span>
                  )}
                  <button
                    type="button"
                    title={
                      pinnedBelowNodeIds.includes(outNode.id)
                        ? "取消节点下方固定"
                        : "固定到节点下方实时查看"
                    }
                    onClick={() => {
                      if (!pinnedBelowNodeIds.includes(outNode.id)) {
                        toggleBelowPin(outNode.id);
                        setDetachedOutputNodeId(null);
                      } else {
                        toggleBelowPin(outNode.id);
                      }
                    }}
                    className={`inline-flex items-center gap-0.5 px-1.5 py-1 rounded-md text-[10.5px] whitespace-nowrap transition-colors ${
                      pinnedBelowNodeIds.includes(outNode.id)
                        ? "text-emerald-700 bg-emerald-50 hover:bg-emerald-100"
                        : "text-zinc-500 hover:text-zinc-900 hover:bg-zinc-200/60"
                    }`}
                  >
                    {pinnedBelowNodeIds.includes(outNode.id) ? <PinOff className="w-3 h-3" /> : <Pin className="w-3 h-3" />}
                    {pinnedBelowNodeIds.includes(outNode.id) ? "取消固定" : "固定节点"}
                  </button>
                  <button
                    type="button"
                    title="打开该节点属性栏"
                    onClick={() => {
                      setInspectedNodeId(outNode.id);
                      setShowOutputCol(false);
                    }}
                    className="px-1.5 py-1 rounded-md text-[10.5px] text-zinc-500 hover:text-zinc-900 hover:bg-zinc-200/60 whitespace-nowrap"
                  >
                    属性
                  </button>
                  <button
                    type="button"
                    title="关闭独立输出窗"
                    onClick={() => setDetachedOutputNodeId(null)}
                    className="p-1 rounded-md text-zinc-400 hover:text-zinc-700 hover:bg-zinc-200/60"
                  >
                    <X className="w-3.5 h-3.5" />
                  </button>
                </div>
              </div>
              <div className="flex-1 overflow-auto p-3 bg-zinc-50/50">
                {!outStep && outNode.data.status === "running" ? (
                  <div className="py-4">
                    <LiveWorkingBanner label="正在执行当前节点，结果将实时更新..." />
                  </div>
                ) : !outStep ? (
                  <div className="h-44 flex flex-col items-center justify-center text-center text-[11px] text-zinc-400 gap-2">
                    <Terminal className="w-5 h-5 text-zinc-300" />
                    <div>尚未运行此节点</div>
                  </div>
                ) : (
                  <StructuredOutputView
                    value={outStep.meta?.body_json ?? outStep.actual ?? outStep.output ?? {}}
                    saveAs={outNode.data.save_as}
                    metrics={outStep.metrics}
                    charts={outStep.meta?.charts}
                    attachments={outStep.attachments}
                    meta={outStep.meta}
                    savedFileUrls={outStep.saved_file_urls}
                    error={outStep.error}
                    branch={outStep.branch}
                    tokenPinned={pinnedTokenNodeIds.includes(outNode.id)}
                    onTogglePinToken={() => togglePinTokenNode(outNode.id)}
                    isRunning={outNode.data.status === "running"}
                    nodeLabel={outNode.data.label || outNode.data.action}
                    templatePrompt={String(outNode.data.params?.prompt || "")}
                    onSendFollowUp={(txt) => {
                      handleRun({ nodeId: outNode.id, prompt: txt });
                    }}
                    onResetSession={() => resetNodeSession(outNode.id)}
                    onCopied={(txt) => showToast(`已复制 ${txt.slice(0, 32)}`)}
                  />
                )}
              </div>
            </div>
          );
        })()}

        {/* Unified Agent Workbench Modal (opened from Properties prompt「放大对话」) */}
        {workbenchNodeId && (() => {
          const wbNode = nodes.find((n) => n.id === workbenchNodeId);
          if (!wbNode) return null;
          const wbStep = nodeOutputs[workbenchNodeId];
          const wbRaw = wbStep?.meta?.body_json ?? wbStep?.actual ?? wbStep?.output;
          const wbAgentData = isAgentOutput(wbRaw) ? wbRaw : null;
          return (
            <AgentWorkbenchModal
              open={true}
              onClose={() => setWorkbenchNodeId(null)}
              nodeLabel={wbNode.data.label || wbNode.data.action}
              templatePrompt={String(wbNode.data.params?.prompt || "")}
              systemPrompt={String(wbNode.data.params?.system_prompt || "")}
              data={wbAgentData}
              isRunning={wbNode.data.status === "running"}
              onSendFollowUp={(txt) => {
                handleRun({ nodeId: wbNode.id, prompt: txt });
              }}
              onResetSession={() => resetNodeSession(wbNode.id)}
              onCopy={(txt) => showToast(`已复制 ${txt.slice(0, 32)}`)}
            />
          );
        })()}

        {/* Pinned Multi-Output Comparison Dock */}
        {pinnedDockOpen && pinnedNodeIds.length > 0 && (
          <div
            onClick={(e) => e.stopPropagation()}
            style={{
              width: pinnedCols === 2 && pinnedNodeIds.length > 1 ? "min(820px, calc(100% - 24px))" : "min(430px, calc(100% - 24px))",
            }}
            className="absolute top-14 right-3 bottom-3 z-20 bg-white/95 backdrop-blur border border-zinc-200/90 rounded-2xl shadow-xl shadow-zinc-900/10 flex flex-col overflow-hidden"
          >
            <div className="px-3.5 py-2.5 bg-zinc-50/95 border-b border-zinc-200/80 flex items-center justify-between gap-2 shrink-0">
              <div className="flex items-center gap-2 min-w-0">
                <Pin className="w-3.5 h-3.5 text-indigo-600 shrink-0" />
                <span className="text-xs font-semibold text-zinc-900">固定输出看板</span>
                <span className="px-1.5 py-0.5 rounded-full bg-indigo-50 text-indigo-700 text-[10px] font-mono">
                  {pinnedNodeIds.length}
                </span>
                <span className="text-[10px] text-zinc-400 truncate hidden sm:inline">
                  运行流程时自动同步最新数据
                </span>
              </div>
              <div className="flex items-center gap-1 shrink-0">
                <button
                  type="button"
                  onClick={() => setPinnedCols((c) => (c === 2 ? 1 : 2))}
                  title={pinnedCols === 2 ? "切换为单列堆叠" : "切换为双列并排对比"}
                  className="p-1.5 rounded-md text-zinc-500 hover:text-zinc-800 hover:bg-zinc-200/60"
                >
                  {pinnedCols === 2 ? (
                    <Rows2 className="w-3.5 h-3.5" />
                  ) : (
                    <Columns2 className="w-3.5 h-3.5" />
                  )}
                </button>
                <button
                  type="button"
                  onClick={clearPinnedNodes}
                  title="清空全部固定项"
                  className="p-1.5 rounded-md text-zinc-400 hover:text-rose-600 hover:bg-rose-50"
                >
                  <Trash2 className="w-3.5 h-3.5" />
                </button>
                <button
                  type="button"
                  onClick={() => setPinnedDockOpen(false)}
                  title="收起看板（保留固定列表）"
                  className="p-1.5 rounded-md text-zinc-400 hover:text-zinc-700 hover:bg-zinc-200/60"
                >
                  <X className="w-3.5 h-3.5" />
                </button>
              </div>
            </div>

            <div className="flex-1 overflow-y-auto p-3 bg-zinc-50/50">
              <div
                className={`grid gap-3 ${
                  pinnedCols === 2 && pinnedNodeIds.length > 1
                    ? "grid-cols-1 md:grid-cols-2"
                    : "grid-cols-1"
                }`}
              >
                {pinnedNodeIds.map((nid) => {
                  const nodeObj = nodes.find((n) => n.id === nid);
                  const stepOut = nodeOutputs[nid];
                  const isOk = stepOut ? (stepOut.ok ?? true) : null;
                  return (
                    <div
                      key={nid}
                      className="bg-white border border-zinc-200/80 rounded-xl shadow-xs flex flex-col overflow-hidden min-w-0"
                    >
                      <div className="px-3 py-2 bg-zinc-50/80 border-b border-zinc-200/70 flex items-center justify-between gap-2">
                        <button
                          type="button"
                          onClick={() => {
                            setSelectedNodeId(nid);
                            setInspectedNodeId(nid);
                          }}
                          title="点击定位并编辑该节点"
                          className="flex items-center gap-1.5 min-w-0 text-left hover:text-indigo-700"
                        >
                          <span
                            className="w-2 h-2 rounded-full shrink-0"
                            style={{ backgroundColor: nodeObj?.data?.color || "#4f46e5" }}
                          />
                          <span className="text-[11px] font-semibold text-zinc-800 truncate">
                            {nodeObj?.data?.label || nodeObj?.data?.action || nid}
                          </span>
                          <span className="text-[10px] font-mono text-zinc-400 shrink-0">
                            #{nid}
                          </span>
                        </button>
                        <div className="flex items-center gap-1.5 shrink-0">
                          {isOk !== null && (
                            <span
                              className={`inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded text-[10px] font-semibold ${
                                isOk
                                  ? "bg-emerald-50 text-emerald-700"
                                  : "bg-rose-50 text-rose-700"
                              }`}
                            >
                              {isOk ? (
                                <CheckCircle2 className="w-2.5 h-2.5" />
                              ) : (
                                <XCircle className="w-2.5 h-2.5" />
                              )}
                              {isOk ? "完成" : "失败"}
                            </span>
                          )}
                          {typeof stepOut?.duration_ms === "number" && (
                            <span className="text-[10px] font-mono text-zinc-400">
                              {stepOut.duration_ms.toFixed(1)}ms
                            </span>
                          )}
                          <button
                            type="button"
                            onClick={() => togglePinNode(nid)}
                            title="取消固定"
                            className="p-0.5 rounded text-zinc-400 hover:text-zinc-700 hover:bg-zinc-200/70"
                          >
                            <X className="w-3 h-3" />
                          </button>
                        </div>
                      </div>
                      <div className="p-2.5 overflow-auto max-h-[340px]">
                        {!stepOut ? (
                          <div className="py-6 text-center text-[11px] text-zinc-400">
                            尚未运行，点击「运行」后自动刷新此节点输出
                          </div>
                        ) : (
                          <StructuredOutputView
                            value={stepOut.meta?.body_json ?? stepOut.actual ?? stepOut.output ?? {}}
                            saveAs={nodeObj?.data?.save_as}
                            metrics={stepOut.metrics}
                            charts={stepOut.meta?.charts}
                            attachments={stepOut.attachments}
                            meta={stepOut.meta}
                            savedFileUrls={stepOut.saved_file_urls}
                            error={stepOut.error}
                            branch={stepOut.branch}
                            onCopied={(t) => showToast(`已复制 ${t.slice(0, 32)}`)}
                          />
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>
          </div>
        )}

        <ReactFlow
          nodes={nodes.map((n) => {
            const st = nodeOutputs[n.id];
            return {
              ...n,
              data: {
                ...n.data,
                hasOutput: Boolean(st),
                liveActivity: nodeLiveActivity[n.id] || "",
                onOpenOutputOnly: () => {
                  setDetachedOutputNodeId(n.id);
                  if (inspectedNodeId === n.id) setShowOutputCol(false);
                },
              },
            };
          })}
          edges={(() => {
            const pairGroups = new Map<string, string[]>();
            for (const e of edges) {
              const key = `${e.source}::${e.target}`;
              const arr = pairGroups.get(key) || [];
              arr.push(e.id);
              pairGroups.set(key, arr);
            }
            const nodeStatusById = new Map<string, string>();
            for (const n of nodes) {
              nodeStatusById.set(n.id, String(n.data?.status || "idle"));
            }
            return edges.map((e) => {
              const group = pairGroups.get(`${e.source}::${e.target}`) || [e.id];
              const siblingIndex = Math.max(0, group.indexOf(e.id));
              const isSel = e.id === selectedEdgeId;
              const port = e.sourceHandle || "out";
              const isCap = port === "cap";
              const isHook = port === "hook";
              const isCapOrHook = isCap || isHook;
              const targetRunning = nodeStatusById.get(e.target) === "running";
              const targetPulsed = Boolean(pulsedTargets[e.target]);
              const isLiveActive = isCapOrHook && (targetRunning || targetPulsed);
              const callCount = isCapOrHook ? (edgeCallCounts[e.target] || 0) : 0;
              const baseLabel = typeof e.label === "string" ? e.label : "";
              const displayLabel =
                isCapOrHook && callCount > 0
                  ? `${baseLabel || (isHook ? "钩子" : "能力")} ×${callCount}`
                  : e.label;
              const activeStroke = isHook ? "#d97706" : "#7c3aed";
              const baseStyle = e.style || { stroke: "#94a3b8", strokeWidth: 1.75 };
              const computedStyle = isLiveActive
                ? {
                    ...baseStyle,
                    stroke: activeStroke,
                    strokeWidth: 2.8,
                    strokeDasharray: "6 3",
                    filter: isHook
                      ? "drop-shadow(0 0 3px rgba(217,119,6,0.45))"
                      : "drop-shadow(0 0 3px rgba(124,58,237,0.45))",
                  }
                : isSel
                  ? { ...baseStyle, stroke: "#4f46e5", strokeWidth: 2.5 }
                  : baseStyle;
              const computedMarkerEnd = isLiveActive
                ? { type: MarkerType.ArrowClosed, color: activeStroke }
                : isSel
                  ? { type: MarkerType.ArrowClosed, color: "#4f46e5" }
                  : e.markerEnd || { type: MarkerType.ArrowClosed, color: "#94a3b8" };
              return {
                ...e,
                type: "portSmoothStep",
                selected: isSel,
                animated: isLiveActive || Boolean(e.animated),
                label: displayLabel,
                data: {
                  ...(e.data || {}),
                  port,
                  siblingIndex,
                  siblingCount: group.length,
                  isLiveActive,
                  callCount,
                },
                style: computedStyle,
                markerEnd: computedMarkerEnd,
              };
            });
          })()}
          nodeTypes={nodeTypes}
          edgeTypes={edgeTypes}
          onNodesChange={onNodesChange}
          onNodeDragStart={pushHistory}
          onEdgesChange={onEdgesChange}
          onConnect={onConnect}
          onEdgeClick={(_, edge) => {
            setSelectedEdgeId(edge.id);
            setSelectedNodeId(null);
            setNodeCtxMenu(null);
          }}
          onNodeClick={(_, node) => {
            setSelectedNodeId(node.id);
            setSelectedEdgeId(null);
            setNodeCtxMenu(null);
          }}
          onNodeContextMenu={(event, node) => {
            event.preventDefault();
            setSelectedNodeId(node.id);
            const wrap = canvasWrapRef.current?.getBoundingClientRect();
            const nodeEl = (event.target as HTMLElement | null)?.closest?.(
              ".react-flow__node"
            ) as HTMLElement | null;
            if (wrap) {
              const pos = clampPopoverPosition(
                event.clientX - wrap.left,
                event.clientY - wrap.top,
                224,
                300
              );
              setNodeCtxMenu({
                nodeId: node.id,
                x: pos.x,
                y: pos.y,
                anchorRect: nodeEl?.getBoundingClientRect() || null,
              });
            }
          }}
          onNodeDoubleClick={(event, node) => {
            if (
              (event.ctrlKey || event.metaKey) &&
              node.data.action === "control.call_flow" &&
              node.data.params?.flow_id
            ) {
              onOpenFlowTab(String(node.data.params.flow_id));
              return;
            }
            const nodeEl = (event.target as HTMLElement | null)?.closest?.(
              ".react-flow__node"
            ) as HTMLElement | null;
            openNodePopoverNearEvent(node.id, nodeEl?.getBoundingClientRect() || null);
          }}
          onPaneContextMenu={(event) => {
            event.preventDefault();
            openQuickAddPalette(event.clientX, event.clientY);
          }}
          onPaneClick={() => {
            setSelectedNodeId(null);
            setSelectedEdgeId(null);
            setInspectedNodeId(null);
            setFlowSettingsOpen(false);
            setNodeCtxMenu(null);
            setPaletteOpen(false);
          }}
          fitView
          fitViewOptions={{ padding: 0.25 }}
          proOptions={{ hideAttribution: true }}
        >
          <Background gap={18} size={1} color="#e4e4e7" />
          <Controls showInteractive={false} />
          <MiniMap
            nodeColor={(n) => (n.data?.action === "control.call_flow" ? "#6366f1" : "#94a3b8")}
            maskColor="rgba(248,250,252,0.75)"
            style={{ width: 130, height: 85 }}
          />
        </ReactFlow>

        {/* Manual Decide Node-Anchored Floating Popover (non-blocking) */}
        {pendingDecision && (
          <div
            style={
              decisionAnchor.placement === "dock"
                ? undefined
                : { left: `${decisionAnchor.left}px`, top: `${decisionAnchor.top}px` }
            }
            className={`${
              decisionAnchor.placement === "dock" ? "absolute bottom-4 right-4" : "absolute"
            } z-40 w-[360px] max-h-[68vh] bg-white rounded-xl shadow-2xl border border-amber-300/90 overflow-hidden flex flex-col`}
          >
            <div className="px-3.5 py-2.5 bg-amber-50/85 border-b border-amber-200/80 flex items-center justify-between gap-2">
              <div className="flex items-center gap-2 min-w-0">
                <span className="w-2 h-2 rounded-full bg-amber-500 animate-pulse shrink-0" />
                <h3 className="text-xs font-semibold text-zinc-900 truncate">
                  {pendingDecision.title}
                </h3>
              </div>
              <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-amber-100 text-amber-800 shrink-0">
                等待决策
              </span>
            </div>

            <div className="p-3.5 overflow-y-auto space-y-3">
              {pendingDecision.message && (
                <div className="text-[11.5px] text-zinc-700 whitespace-pre-wrap break-words leading-relaxed bg-zinc-50 border border-zinc-200/70 rounded-lg px-2.5 py-2 max-h-32 overflow-y-auto">
                  {pendingDecision.message}
                </div>
              )}

              {pendingDecision.options.length > 0 && (
                <div className="space-y-1.5">
                  {pendingDecision.options.map((opt) => {
                    const selected = decisionChoice === opt.value;
                    return (
                      <button
                        key={opt.value}
                        type="button"
                        onClick={() => setDecisionChoice(opt.value)}
                        className={`w-full text-left px-2.5 py-2 rounded-lg border transition-all ${
                          selected
                            ? "bg-indigo-50/75 border-indigo-400 ring-1 ring-indigo-300"
                            : "bg-white border-zinc-200 hover:bg-zinc-50"
                        }`}
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span className="text-[11.5px] font-medium text-zinc-900">{opt.label}</span>
                          <code className="text-[9.5px] font-mono text-zinc-400">{opt.value}</code>
                        </div>
                        {opt.description && (
                          <div className="text-[10.5px] text-zinc-500 mt-0.5 leading-snug">
                            {opt.description}
                          </div>
                        )}
                      </button>
                    );
                  })}
                </div>
              )}

              {pendingDecision.allow_input && (
                <textarea
                  rows={2}
                  value={decisionComment}
                  onChange={(e) => setDecisionComment(e.target.value)}
                  placeholder={pendingDecision.input_placeholder}
                  className="w-full px-2.5 py-1.5 text-[11.5px] border border-zinc-200 rounded-lg focus:outline-none focus:ring-1 focus:ring-indigo-500 resize-none"
                />
              )}
            </div>

            <div className="px-3.5 py-2.5 bg-zinc-50 border-t border-zinc-200 flex items-center justify-between gap-2">
              <button
                type="button"
                disabled={decisionSubmitting}
                onClick={() => handleSubmitDecision("reject")}
                className="px-2.5 py-1 rounded-md bg-white border border-rose-200 text-rose-700 text-[11px] font-medium hover:bg-rose-50 disabled:opacity-50"
              >
                {pendingDecision.reject_label}
              </button>
              <button
                type="button"
                disabled={decisionSubmitting}
                onClick={() => handleSubmitDecision("confirm")}
                className="px-3 py-1 rounded-md bg-zinc-900 text-white text-[11px] font-medium hover:bg-zinc-800 disabled:opacity-50"
              >
                {decisionSubmitting ? "提交中..." : pendingDecision.confirm_label}
              </button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
};

export const FlowCanvasPane: React.FC<FlowCanvasPaneProps> = (props) => (
  <ReactFlowProvider>
    <FlowCanvasInner {...props} />
  </ReactFlowProvider>
);
