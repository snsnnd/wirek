import "@xyflow/react/dist/style.css";
import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  addEdge,
  Background,
  Connection,
  Controls,
  Edge,
  MarkerType,
  MiniMap,
  Node,
  ReactFlow,
  ReactFlowProvider,
  useEdgesState,
  useNodesState,
  useReactFlow,
} from "@xyflow/react";
import {
  ArrowUpRight,
  CheckCircle2,
  Clock,
  Columns2,
  Copy,
  GitBranch,
  LayoutGrid,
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
  Terminal,
  Trash2,
  Undo2,
  X,
  XCircle,
} from "lucide-react";
import { api, FlowDoc, FlowListItem, InterfaceCollection, InterfaceEndpoint, LiveRunOutput, PluginPack, StepMeta } from "../api";
import { CascadingAddMenu } from "./CascadingAddMenu";
import { formatShortcut, matchesShortcut, ShortcutConfig } from "../shortcuts";
import { CodeEditor } from "./CodeEditor";
import { FlowNodeCard, FlowNodeData } from "./FlowNodeCard";
import { StructuredOutputView } from "./StructuredOutputView";

const nodeTypes = { flowNode: FlowNodeCard };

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

  // Pinned multi-output dock (watch multiple waveforms / JSON outputs side-by-side)
  const pinStorageKey = `testhub_pinned_outputs:${projectId}:${flowId}`;
  const [pinnedNodeIds, setPinnedNodeIds] = useState<string[]>(() => {
    try {
      const raw = localStorage.getItem(`testhub_pinned_outputs:${projectId}:${flowId}`);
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
  const [toast, setToast] = useState<string>("");
  const [dirty, setDirty] = useState<boolean>(false);
  useEffect(() => {
    onDirtyChange?.(dirty);
  }, [dirty, onDirtyChange]);
  const [reloadNonce, setReloadNonce] = useState<number>(0);
  const [past, setPast] = useState<Array<{ nodes: Node<FlowNodeData>[]; edges: Edge[] }>>([]);
  const [future, setFuture] = useState<Array<{ nodes: Node<FlowNodeData>[]; edges: Edge[] }>>([]);
  const lastInsertSeq = useRef<number>(0);
  const lastSelfSaveAtRef = useRef<number>(0);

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

  // Load flow document
  useEffect(() => {
    let alive = true;
    setSelectedNodeId(null);
    setSelectedEdgeId(null);
    setInspectedNodeId(null);
    setNodeCtxMenu(null);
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
              portLabels: curPortLabels,
              status: "idle",
              scriptName: curScriptMap[n.action],
              onJumpSubflow: onOpenFlowTab,
              onJumpScript: onOpenScriptTab,
            },
          };
        });
        const rfEdges: Edge[] = (doc.edges || []).map((e, i) => {
          const port = !e.port || e.port === "always" ? "out" : e.port;
          const lbl = curPortLabels[port] ? curPortLabels[port] : undefined;
          return {
            id: `e_${e.from}_${e.to}_${port}_${i}`,
            source: e.from,
            target: e.to,
            sourceHandle: port,
            label: lbl,
            type: "smoothstep",
            markerEnd: { type: MarkerType.ArrowClosed, color: "#94a3b8" },
            style: { stroke: "#94a3b8", strokeWidth: 1.75 },
          };
        });
        setNodes(rfNodes);
        setEdges(rfEdges);
        setDirty(false);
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

  // Live reload when external Agent/CLI/MCP edits this flow on disk
  useEffect(() => {
    if (!fsTick || fsTick.tick === 0) return;
    const myPath = `flows/${flowId}.yaml`;
    if (fsTick.changed.some((c) => c === myPath || c === `flows/${flowId}.yml`)) {
      if (Date.now() - lastSelfSaveAtRef.current < 2500) return;
      if (!dirty) {
        setReloadNonce((n) => n + 1);
        showToast("已从磁盘同步最新改动");
      } else {
        showToast("磁盘文件已外部更新（当前有未保存修改）");
      }
    }
  }, [fsTick, flowId, dirty]);

  const addSubflowNode = useCallback(
    (target: FlowListItem, pos?: { x: number; y: number }) => {
      const id = `sub_${Date.now().toString(36).slice(-4)}`;
      const position = pos || { x: 100 + nodes.length * 60, y: 120 + (nodes.length % 3) * 80 };
      const newNode: Node<FlowNodeData> = {
        id,
        type: "flowNode",
        position,
        data: {
          label: target.name || target.id,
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

  const addActionNode = (atom: StepMeta, pos?: { x: number; y: number }) => {
    const id = `n_${Date.now().toString(36).slice(-4)}`;
    const defaults: Record<string, any> = {};
    const props = atom.params_schema?.properties || {};
    Object.entries(props).forEach(([k, v]: [string, any]) => {
      if (v && v.default !== undefined) defaults[k] = v.default;
    });
    const newNode: Node<FlowNodeData> = {
      id,
      type: "flowNode",
      position: pos || { x: 120 + nodes.length * 50, y: 120 + (nodes.length % 3) * 70 },
      data: {
        label: atom.label || atom.action,
        action: atom.action,
        color: atom.color || "#3b82f6",
        save_as: "",
        params: defaults,
        ports: atom.ports && atom.ports.length ? atom.ports : ["out"],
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
      setNodeCtxMenu(null);
    },
    [inspectedNodeId, pushHistory, selectedNodeId, setEdges, setNodes]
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

  const handleAutoLayout = useCallback(() => {
    if (nodes.length === 0) return;
    const indeg = new Map<string, number>();
    const adj = new Map<string, string[]>();
    nodes.forEach((n) => {
      indeg.set(n.id, 0);
      adj.set(n.id, []);
    });
    edges.forEach((e) => {
      if (adj.has(e.source) && indeg.has(e.target) && e.source !== e.target) {
        adj.get(e.source)!.push(e.target);
        indeg.set(e.target, (indeg.get(e.target) || 0) + 1);
      }
    });

    const layer = new Map<string, number>();
    const queue: string[] = [];
    nodes.forEach((n) => {
      if ((indeg.get(n.id) || 0) === 0) {
        layer.set(n.id, 0);
        queue.push(n.id);
      }
    });
    if (queue.length === 0) {
      layer.set(nodes[0].id, 0);
      queue.push(nodes[0].id);
    }

    while (queue.length > 0) {
      const u = queue.shift()!;
      const lu = layer.get(u) || 0;
      for (const v of adj.get(u) || []) {
        const nextL = Math.max(layer.get(v) || 0, lu + 1);
        layer.set(v, nextL);
        const rem = (indeg.get(v) || 1) - 1;
        indeg.set(v, rem);
        if (rem === 0) queue.push(v);
      }
    }

    let maxLayer = 0;
    layer.forEach((l) => {
      if (l > maxLayer) maxLayer = l;
    });
    nodes.forEach((n) => {
      if (!layer.has(n.id)) layer.set(n.id, maxLayer + 1);
    });

    const columns = new Map<number, Node<FlowNodeData>[]>();
    nodes.forEach((n) => {
      const col = layer.get(n.id) || 0;
      if (!columns.has(col)) columns.set(col, []);
      columns.get(col)!.push(n);
    });

    const COL_GAP = 300;
    const ROW_GAP = 135;
    let maxColSize = 1;
    columns.forEach((list) => {
      if (list.length > maxColSize) maxColSize = list.length;
    });
    const totalH = (maxColSize - 1) * ROW_GAP;

    const posMap = new Map<string, { x: number; y: number }>();
    columns.forEach((list, col) => {
      list.sort((a, b) => a.position.y - b.position.y);
      const colH = (list.length - 1) * ROW_GAP;
      const startY = 90 + Math.round((totalH - colH) / 2);
      list.forEach((n, rowIdx) => {
        posMap.set(n.id, { x: 60 + col * COL_GAP, y: startY + rowIdx * ROW_GAP });
      });
    });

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
  }, [nodes, edges, pushHistory, setNodes, fitView]);

  const onConnect = useCallback(
    (conn: Connection) => {
      pushHistory();
      setEdges((eds) =>
        addEdge(
          {
            ...conn,
            type: "smoothstep",
            markerEnd: { type: MarkerType.ArrowClosed, color: "#94a3b8" },
            style: { stroke: "#94a3b8", strokeWidth: 1.75 },
          },
          eds
        )
      );
    },
    [pushHistory, setEdges]
  );

  const onDragOver = useCallback((e: React.DragEvent) => {
    if (e.dataTransfer.types.includes("application/x-testhub-flow")) {
      e.preventDefault();
      e.dataTransfer.dropEffect = "copy";
    }
  }, []);

  const onDrop = useCallback(
    (e: React.DragEvent) => {
      const raw = e.dataTransfer.getData("application/x-testhub-flow");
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

  const buildPayload = (): FlowDoc => ({
    id: flowId,
    name: flowDoc?.name || flowId,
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
    })),
    edges: edges.map((e) => ({
      from: e.source,
      to: e.target,
      port: !e.sourceHandle || e.sourceHandle === "always" ? "out" : e.sourceHandle,
    })),
  });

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

  const handleRun = async () => {
    setRunning(true);
    setNodes((nds) => nds.map((n) => ({ ...n, data: { ...n.data, status: "running" } })));
    try {
      const payload = buildPayload();
      lastSelfSaveAtRef.current = Date.now();
      await api.saveFlow(projectId, payload);
      const effectiveEnv = activeEnv || payload.default_env || "";
      const res = await api.startJob(projectId, payload, effectiveEnv);
      const jobId = res.job_id;

      let job: any = null;
      for (let i = 0; i < 60; i++) {
        await new Promise((r) => setTimeout(r, 250));
        job = await api.getJob(jobId);
        if (job.status && !["queued", "running"].includes(job.status)) break;
      }

      const result = job?.result || {};
      const steps: any[] = result.steps || [];
      const stepStatus = new Map<string, "ok" | "error">();
      const outputsByNode: Record<string, any> = {};
      steps.forEach((st) => {
        const sid = st.node_id || st.id;
        if (sid) {
          stepStatus.set(sid, (st.ok ?? st.passed ?? true) ? "ok" : "error");
          outputsByNode[sid] = st;
        }
      });
      setNodeOutputs(outputsByNode);

      setNodes((nds) =>
        nds.map((n) => ({
          ...n,
          data: {
            ...n.data,
            status: stepStatus.get(n.id) || (result.ok ? "ok" : "idle"),
          },
        }))
      );

      const summary = result.summary || {};
      const isOk = Boolean(
        summary.ok ?? result.ok ?? result.overall_passed ?? job?.status === "completed"
      );
      showToast(isOk ? "运行完成（双击节点查看输出）" : "运行失败（双击节点查看报错）");
      onRunOutput({
        flow_id: flowId,
        flow_name: payload.name,
        ok: isOk,
        exec_status: summary.exec_status || result.exec_status || job?.status,
        duration_ms: summary.duration_ms ?? result.duration_ms ?? job?.duration_ms,
        finished_at: new Date().toLocaleTimeString(),
        error: job?.error || result.error || "",
        steps,
      });
    } catch (err: any) {
      setNodes((nds) => nds.map((n) => ({ ...n, data: { ...n.data, status: "error" } })));
      showToast(`运行异常: ${err.message || String(err)}`);
      onRunOutput({
        flow_id: flowId,
        flow_name: flowDoc?.name || flowId,
        ok: false,
        finished_at: new Date().toLocaleTimeString(),
        error: err.message || String(err),
        steps: [],
      });
    } finally {
      setRunning(false);
    }
  };

  // Customizable global keyboard shortcuts
  const saveRef = useRef(handleSave);
  saveRef.current = handleSave;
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
      const tag = (e.target as HTMLElement | null)?.tagName;
      const isEditable =
        tag === "INPUT" ||
        tag === "TEXTAREA" ||
        tag === "SELECT" ||
        Boolean((e.target as HTMLElement | null)?.closest?.(".cm-editor"));
      if (isEditable) return;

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
    openQuickAddPalette,
    selectedNodeId,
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
    return callableFlows.filter((f) => `${f.id} ${f.name}`.toLowerCase().includes(q));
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
              title="自动整理布局"
              className="p-1.5 text-zinc-600 hover:bg-zinc-50 border-l border-zinc-200 disabled:opacity-30"
            >
              <LayoutGrid className="w-3.5 h-3.5" />
            </button>
          </div>

          {/* Clickable Flow Settings Pill */}
          <button
            type="button"
            onClick={() => {
              setFlowSettingsOpen((v) => !v);
              setPaletteOpen(false);
              setNodeCtxMenu(null);
            }}
            title="编辑流程名称、说明、默认环境与初始变量"
            className={`inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg border shadow-sm text-[11px] font-mono transition-colors ${
              flowSettingsOpen
                ? "bg-zinc-900 text-white border-zinc-900"
                : "bg-white/95 border-zinc-200/90 text-zinc-600 hover:bg-zinc-50"
            }`}
          >
            <SlidersHorizontal className="w-3 h-3 opacity-75" />
            <span>flows/{flowId}.yaml</span>
            {flowDoc?.default_env && (
              <span className="px-1.5 py-0.5 rounded bg-emerald-50 text-emerald-700 text-[10px]">
                {flowDoc.default_env}
              </span>
            )}
          </button>
        </div>

        {/* Floating Top-Right Actions */}
        <div className="absolute top-3 right-3 z-10 flex items-center gap-2">
          {toast && (
            <span className="px-2.5 py-1 rounded-lg bg-zinc-900 text-white text-xs shadow">
              {toast}
            </span>
          )}
          {environments.length > 0 && (
            <select
              value={activeEnv}
              onChange={(e) => onSelectEnv(e.target.value)}
              title="选择本次运行环境（优先于流程默认环境）"
              className="px-2.5 py-1.5 rounded-lg bg-white border border-zinc-200 shadow-sm text-xs font-mono text-zinc-700 focus:outline-none focus:ring-1 focus:ring-zinc-400"
            >
              <option value="">
                {flowDoc?.default_env ? `跟随流程 (${flowDoc.default_env})` : "默认环境"}
              </option>
              {environments.map((ev) => (
                <option key={ev.name} value={ev.name}>
                  env: {ev.name}
                </option>
              ))}
            </select>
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
          <button
            type="button"
            disabled={running}
            onClick={handleRun}
            className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-lg bg-zinc-900 text-white shadow-sm text-xs font-medium hover:bg-zinc-800 disabled:opacity-50"
          >
            <Play className="w-3.5 h-3.5 fill-current" />
            {running ? "运行中..." : "运行"}
          </button>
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
          <div className="absolute top-14 left-3 z-30 w-80 bg-white border border-zinc-200 rounded-xl shadow-xl p-4 space-y-3">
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
            <div className="space-y-1">
              <label className="text-[11px] text-zinc-500">显示名称</label>
              <input
                value={flowDoc?.name || ""}
                onChange={(e) => {
                  setDirty(true);
                  setFlowDoc((d) => (d ? { ...d, name: e.target.value } : d));
                }}
                className="w-full px-2.5 py-1.5 text-xs border border-zinc-200 rounded-md focus:outline-none focus:ring-1 focus:ring-indigo-500"
              />
            </div>
            <div className="space-y-1">
              <label className="text-[11px] text-zinc-500">流程默认环境 (default_env)</label>
              <select
                value={flowDoc?.default_env || ""}
                onChange={(e) => {
                  setDirty(true);
                  setFlowDoc((d) => (d ? { ...d, default_env: e.target.value } : d));
                }}
                className="w-full px-2.5 py-1.5 text-xs font-mono border border-zinc-200 rounded-md bg-white focus:outline-none focus:ring-1 focus:ring-indigo-500"
              >
                <option value="">不绑定（跟随右上角 / 父流程环境）</option>
                {environments.map((ev) => (
                  <option key={ev.name} value={ev.name}>
                    {ev.name}.yaml {ev.description ? `(${ev.description})` : ""}
                  </option>
                ))}
              </select>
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
            onClose={() => setPaletteOpen(false)}
          />
        )}

        {/* Node Right-Click Context Menu */}
        {nodeCtxMenu && ctxMenuNode && (
          <div
            style={{ left: `${nodeCtxMenu.x}px`, top: `${nodeCtxMenu.y}px` }}
            onClick={(e) => e.stopPropagation()}
            className="absolute z-40 w-48 bg-white border border-zinc-200 rounded-xl shadow-xl py-1.5 text-xs"
          >
            <button
              type="button"
              onClick={() => openNodePopoverNearEvent(ctxMenuNode.id, nodeCtxMenu.anchorRect)}
              className="w-full px-3 py-1.5 text-left text-zinc-800 hover:bg-zinc-100 flex items-center gap-2"
            >
              <SlidersHorizontal className="w-3.5 h-3.5 text-zinc-500" />
              打开属性与输出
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
              onClick={() => duplicateNodeById(ctxMenuNode.id)}
              className="w-full px-3 py-1.5 text-left text-zinc-700 hover:bg-zinc-100 flex items-center gap-2"
            >
              <Copy className="w-3.5 h-3.5 text-zinc-400" />
              复制节点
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
                  title={showOutputCol ? "隐藏输出栏" : "显示输出栏"}
                  onClick={() => setShowOutputCol((v) => !v)}
                  className={`px-2 py-1 rounded-md text-[11px] font-medium inline-flex items-center gap-1 transition-colors ${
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
                      <select
                        value={String(inspectedNode.data.params?.flow_id || "")}
                        onChange={(e) => {
                          const fid = e.target.value;
                          const found = allFlows.find((f) => f.id === fid);
                          updateInspectedParam("flow_id", fid);
                          if (found) updateInspectedNode({ label: found.name });
                        }}
                        className="w-full px-2.5 py-1.5 text-xs font-mono border border-indigo-200 bg-indigo-50/30 rounded-md focus:outline-none focus:ring-1 focus:ring-indigo-500"
                      >
                        <option value="">-- 选择项目子流程 --</option>
                        {callableFlows.map((f) => (
                          <option key={f.id} value={f.id}>
                            {f.id}.yaml ({f.name})
                          </option>
                        ))}
                      </select>
                    </div>

                    <div className="space-y-1">
                      <label className="text-[11px] font-medium text-zinc-600">
                        子流程运行环境 (env)
                      </label>
                      <select
                        value={String(inspectedNode.data.params?.env || "")}
                        onChange={(e) => updateInspectedParam("env", e.target.value)}
                        className="w-full px-2.5 py-1.5 text-xs font-mono border border-zinc-200 bg-white rounded-md focus:outline-none focus:ring-1 focus:ring-indigo-500"
                      >
                        <option value="">继承父流程环境</option>
                        {environments.map((ev) => (
                          <option key={ev.name} value={ev.name}>
                            {ev.name}.yaml {ev.description ? `(${ev.description})` : ""}
                          </option>
                        ))}
                      </select>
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
                    {Object.entries(inspectedMeta?.params_schema?.properties || {}).map(
                      ([k, schema]: [string, any]) => {
                        const val = inspectedNode.data.params?.[k];
                        const type = schema?.type || "string";
                        const isReq = (inspectedMeta?.params_schema?.required || []).includes(k);
                        const hasEnum = Array.isArray(schema?.enum) && schema.enum.length > 0;
                        const isJson = type === "object" || type === "array";
                        return (
                          <div key={k} className="space-y-1">
                            <label className="text-[11px] text-zinc-600 flex items-center justify-between gap-2">
                              <span className="truncate">
                                {schema?.title || k}
                                {isReq && <span className="text-rose-500 ml-0.5">*</span>}
                              </span>
                              <span className="text-[10px] font-mono text-zinc-400 shrink-0">
                                {k}
                              </span>
                            </label>
                            {hasEnum ? (
                              <select
                                value={val ?? ""}
                                onChange={(e) => updateInspectedParam(k, e.target.value)}
                                className="w-full px-2 py-1.5 text-xs font-mono border border-zinc-200 rounded-md bg-white focus:outline-none focus:ring-1 focus:ring-indigo-500"
                              >
                                <option value="">-- 请选择 --</option>
                                {schema.enum.map((opt: any) => (
                                  <option key={String(opt)} value={String(opt)}>
                                    {String(opt)}
                                  </option>
                                ))}
                              </select>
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
                      }
                    )}
                    {Object.keys(inspectedMeta?.params_schema?.properties || {}).length === 0 && (
                      <div className="text-xs text-zinc-400">该积木无需额外参数</div>
                    )}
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
                            (inspectedStepOutput.ok ?? inspectedStepOutput.passed ?? true)
                              ? "bg-emerald-50 text-emerald-700"
                              : "bg-rose-50 text-rose-700"
                          }`}
                        >
                          {(inspectedStepOutput.ok ?? inspectedStepOutput.passed ?? true) ? (
                            <CheckCircle2 className="w-3 h-3" />
                          ) : (
                            <XCircle className="w-3 h-3" />
                          )}
                          {(inspectedStepOutput.ok ?? inspectedStepOutput.passed ?? true)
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
                    {!inspectedStepOutput ? (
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
                        error={inspectedStepOutput.error}
                        branch={inspectedStepOutput.branch}
                        onCopied={(txt) => showToast(`已复制 ${txt.slice(0, 32)}`)}
                      />
                    )}
                  </div>
                </div>
              )}
            </div>
          </div>
        )}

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
                  const isOk = stepOut ? (stepOut.ok ?? stepOut.passed ?? true) : null;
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
          nodes={nodes}
          edges={edges.map((e) =>
            e.id === selectedEdgeId
              ? {
                  ...e,
                  style: { stroke: "#4f46e5", strokeWidth: 2.5 },
                  markerEnd: { type: MarkerType.ArrowClosed, color: "#4f46e5" },
                }
              : e
          )}
          nodeTypes={nodeTypes}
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
                196,
                180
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
      </div>
    </div>
  );
};

export const FlowCanvasPane: React.FC<FlowCanvasPaneProps> = (props) => (
  <ReactFlowProvider>
    <FlowCanvasInner {...props} />
  </ReactFlowProvider>
);
