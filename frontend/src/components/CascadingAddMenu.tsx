import React, { useEffect, useMemo, useState } from "react";
import {
  Check,
  ChevronRight,
  Folder,
  GitBranch,
  Globe,
  Layers,
  Puzzle,
  Search,
  SlidersHorizontal,
  Sparkles,
  X,
} from "lucide-react";
import { FlowListItem, InterfaceCollection, InterfaceEndpoint, PluginMcpToolMeta, PluginPack, PluginSkillMeta, StepMeta } from "../api";

interface FlowFolderNode {
  name: string;
  folders: Map<string, FlowFolderNode>;
  flows: FlowListItem[];
}

function buildFlowTree(flows: FlowListItem[]): FlowFolderNode {
  const root: FlowFolderNode = { name: "", folders: new Map(), flows: [] };
  for (const f of flows) {
    const parts = f.id.split("/").filter(Boolean);
    if (parts.length <= 1) {
      root.flows.push(f);
      continue;
    }
    let cur = root;
    for (let i = 0; i < parts.length - 1; i++) {
      const seg = parts[i];
      let next = cur.folders.get(seg);
      if (!next) {
        next = { name: seg, folders: new Map(), flows: [] };
        cur.folders.set(seg, next);
      }
      cur = next;
    }
    cur.flows.push(f);
  }
  return root;
}

const FlowFolderCascade: React.FC<{
  node: FlowFolderNode;
  flipLeft?: boolean;
  onSelectFlow: (flow: FlowListItem) => void;
}> = ({ node, flipLeft, onSelectFlow }) => {
  const [hoveredFolder, setHoveredFolder] = useState<string | null>(null);
  const folderEntries = useMemo(
    () => Array.from(node.folders.entries()).sort(([a], [b]) => a.localeCompare(b)),
    [node]
  );

  return (
    <div className="relative w-56 bg-white border border-zinc-200 rounded-xl shadow-xl shadow-zinc-900/10 py-1.5">
      {folderEntries.length === 0 && node.flows.length === 0 && (
        <div className="px-3 py-2 text-xs text-zinc-400">暂无可调用流程</div>
      )}

      {folderEntries.map(([fname, child]) => {
        const active = hoveredFolder === fname;
        return (
          <div
            key={fname}
            className="relative"
            onMouseEnter={() => setHoveredFolder(fname)}
          >
            <div
              className={`mx-1.5 px-2.5 py-1.5 rounded-lg flex items-center justify-between gap-2 text-xs cursor-default transition-colors ${
                active ? "bg-indigo-50 text-indigo-700 font-medium" : "text-zinc-700 hover:bg-zinc-100"
              }`}
            >
              <span className="inline-flex items-center gap-2 min-w-0">
                <Folder className="w-3.5 h-3.5 text-amber-500 shrink-0" />
                <span className="truncate">{fname}</span>
              </span>
              <ChevronRight className="w-3.5 h-3.5 text-zinc-400 shrink-0" />
            </div>

            {active && (
              <div className={`absolute top-0 z-40 ${flipLeft ? "right-full pr-1" : "left-full pl-1"}`}>
                <FlowFolderCascade node={child} flipLeft={flipLeft} onSelectFlow={onSelectFlow} />
              </div>
            )}
          </div>
        );
      })}

      {folderEntries.length > 0 && node.flows.length > 0 && (
        <div className="my-1 border-t border-zinc-100" />
      )}

      {node.flows.map((f) => {
        const base = f.id.includes("/") ? f.id.slice(f.id.lastIndexOf("/") + 1) : f.id;
        return (
          <button
            key={f.id}
            type="button"
            onMouseEnter={() => setHoveredFolder(null)}
            onClick={() => onSelectFlow(f)}
            className="w-[calc(100%-12px)] mx-1.5 px-2.5 py-1.5 rounded-lg text-left hover:bg-indigo-50/80 flex items-center gap-2 transition-colors"
          >
            <GitBranch className="w-3.5 h-3.5 text-indigo-600 shrink-0" />
            <div className="min-w-0 flex-1">
              <div className="text-xs font-medium text-zinc-800 truncate">{f.name}</div>
              <div className="text-[10px] font-mono text-indigo-500 truncate">{base}.yaml</div>
            </div>
          </button>
        );
      })}
    </div>
  );
};

export interface CascadingAddMenuProps {
  x: number;
  y: number;
  flipLeft?: boolean;
  callableFlows: FlowListItem[];
  interfaces: InterfaceCollection[];
  atoms: StepMeta[];
  packs: PluginPack[];
  scriptActionMap: Record<string, string>;
  onSelectFlow: (flow: FlowListItem) => void;
  onSelectInterface: (ep: InterfaceEndpoint, col: InterfaceCollection) => void;
  onSelectAtom: (atom: StepMeta) => void;
  skills?: PluginSkillMeta[];
  mcpTools?: PluginMcpToolMeta[];
  onSelectSkill?: (skill: PluginSkillMeta) => void;
  onSelectMcpTool?: (tool: PluginMcpToolMeta) => void;
  flowMode?: string;
  flowSettingsShortcut?: string;
  onChangeFlowMode?: (mode: "once" | "dataset" | "repeat") => void;
  onOpenFlowSettings?: () => void;
  onClose: () => void;
}

function methodBadgeClass(method: string): string {
  const m = method.toUpperCase();
  if (m === "GET") return "bg-emerald-50 text-emerald-700 border-emerald-200/80";
  if (m === "POST") return "bg-blue-50 text-blue-700 border-blue-200/80";
  if (m === "PUT" || m === "PATCH") return "bg-amber-50 text-amber-700 border-amber-200/80";
  if (m === "DELETE") return "bg-rose-50 text-rose-700 border-rose-200/80";
  return "bg-zinc-100 text-zinc-600 border-zinc-200";
}

export const CascadingAddMenu: React.FC<CascadingAddMenuProps> = ({
  x,
  y,
  flipLeft = false,
  callableFlows,
  interfaces,
  atoms,
  packs,
  scriptActionMap,
  onSelectFlow,
  onSelectInterface,
  onSelectAtom,
  skills = [],
  mcpTools = [],
  onSelectSkill,
  onSelectMcpTool,
  flowMode = "once",
  flowSettingsShortcut = "",
  onChangeFlowMode,
  onOpenFlowSettings,
  onClose,
}) => {
  const [query, setQuery] = useState("");
  const [activeIdx, setActiveIdx] = useState(0);
  const [hoveredRoot, setHoveredRoot] = useState<"flows" | "interfaces" | "nodes" | "ai_assets" | "mode" | null>(null);
  const [hoveredPlugin, setHoveredPlugin] = useState<string | null>(null);
  const [hoveredInterfaceCol, setHoveredInterfaceCol] = useState<string | null>(null);
  const [hoveredAiGroup, setHoveredAiGroup] = useState<"skills" | "mcp" | null>(null);
  const [hoveredSkillPack, setHoveredSkillPack] = useState<string | null>(null);
  const [hoveredMcpPack, setHoveredMcpPack] = useState<string | null>(null);

  const totalEndpoints = useMemo(
    () => interfaces.reduce((acc, c) => acc + (c.endpoints?.length || 0), 0),
    [interfaces]
  );

  const enabledAtoms = useMemo(() => atoms.filter((a) => a.enabled && !a.hidden_in_palette), [atoms]);
  const hasAiPlugin = useMemo(
    () =>
      enabledAtoms.some(
        (a) =>
          a.pack_id === "agent_control" ||
          a.pack_id === "harness" ||
          a.action.startsWith("agent_control.") ||
          a.action.startsWith("harness.")
      ),
    [enabledAtoms]
  );
  const flowTree = useMemo(() => buildFlowTree(callableFlows), [callableFlows]);

  const skillGroups = useMemo(() => {
    const packName = new Map<string, string>();
    const packOrder = new Map<string, number>();
    packs.forEach((p, idx) => {
      packName.set(p.id, p.name);
      packOrder.set(p.id, p.order ?? idx);
    });
    const map = new Map<string, { id: string; label: string; order: number; items: PluginSkillMeta[] }>();
    for (const sk of skills) {
      const gid = sk.pack_id || "core";
      const label = gid === "core" ? "核心内置" : packName.get(gid) || gid;
      const order = gid === "core" ? -1 : packOrder.get(gid) ?? 999;
      let grp = map.get(gid);
      if (!grp) {
        grp = { id: gid, label, order, items: [] };
        map.set(gid, grp);
      }
      grp.items.push(sk);
    }
    return Array.from(map.values()).sort((a, b) => a.order - b.order || a.label.localeCompare(b.label));
  }, [skills, packs]);

  const mcpGroups = useMemo(() => {
    const packName = new Map<string, string>();
    const packOrder = new Map<string, number>();
    packs.forEach((p, idx) => {
      packName.set(p.id, p.name);
      packOrder.set(p.id, p.order ?? idx);
    });
    const map = new Map<string, { id: string; label: string; order: number; items: PluginMcpToolMeta[] }>();
    for (const tool of mcpTools) {
      const gid = tool.pack_id || "mcp";
      const label = packName.get(gid) || gid;
      const order = packOrder.get(gid) ?? 999;
      let grp = map.get(gid);
      if (!grp) {
        grp = { id: gid, label, order, items: [] };
        map.set(gid, grp);
      }
      grp.items.push(tool);
    }
    return Array.from(map.values()).sort((a, b) => a.order - b.order || a.label.localeCompare(b.label));
  }, [mcpTools, packs]);

  // Group enabled atoms by plugin pack (separating custom project @action scripts into their own group)
  const pluginGroups = useMemo(() => {
    const packNameMap = new Map<string, string>();
    packs.forEach((p) => packNameMap.set(p.id, p.name));

    const map = new Map<string, { id: string; label: string; isCustom?: boolean; atoms: StepMeta[] }>();
    for (const a of enabledAtoms) {
      const isCustom = Boolean(scriptActionMap[a.action]);
      const gid = isCustom ? "__custom_scripts__" : a.pack_id || "other";
      const glabel = isCustom
        ? "项目脚本 (@action)"
        : packNameMap.get(gid) || a.group || gid;
      let grp = map.get(gid);
      if (!grp) {
        grp = { id: gid, label: glabel, isCustom, atoms: [] };
        map.set(gid, grp);
      }
      grp.atoms.push(a);
    }

    const orderMap = new Map<string, number>();
    packs.forEach((p, idx) => orderMap.set(p.id, p.order ?? idx));

    return Array.from(map.values()).sort((a, b) => {
      if (a.isCustom && !b.isCustom) return -1;
      if (!a.isCustom && b.isCustom) return 1;
      return (orderMap.get(a.id) ?? 99) - (orderMap.get(b.id) ?? 99);
    });
  }, [enabledAtoms, packs, scriptActionMap]);

  // Search mode flat results
  const trimmed = query.trim().toLowerCase();
  const searchResults = useMemo(() => {
    if (!trimmed) return [];
    const flowHits = callableFlows
      .filter((f) => `${f.id} ${f.name}`.toLowerCase().includes(trimmed))
      .map((f) => ({ kind: "flow" as const, key: `f:${f.id}`, flow: f }));
    const ifaceHits: Array<{
      kind: "interface";
      key: string;
      ep: InterfaceEndpoint;
      col: InterfaceCollection;
    }> = [];
    for (const col of interfaces) {
      for (const ep of col.endpoints || []) {
        if (`${col.title} ${ep.method} ${ep.path} ${ep.summary || ""}`.toLowerCase().includes(trimmed)) {
          ifaceHits.push({
            kind: "interface",
            key: `if:${col.name}:${ep.method}:${ep.path}`,
            ep,
            col,
          });
          if (ifaceHits.length >= 20) break;
        }
      }
      if (ifaceHits.length >= 20) break;
    }
    const atomHits = enabledAtoms
      .filter((a) => `${a.action} ${a.label} ${a.group} ${a.description || ""}`.toLowerCase().includes(trimmed))
      .slice(0, 30)
      .map((a) => ({ kind: "atom" as const, key: `a:${a.action}`, atom: a }));
    const skillHits =
      hasAiPlugin && onSelectSkill
        ? skills
            .filter((s) => `${s.name} ${s.description || ""} ${s.pack_id || ""}`.toLowerCase().includes(trimmed))
            .slice(0, 15)
            .map((s) => ({ kind: "skill" as const, key: `sk:${s.name}`, skill: s }))
        : [];
    const mcpHits =
      hasAiPlugin && onSelectMcpTool
        ? mcpTools
            .filter((t) => `${t.name} ${t.description || ""} ${t.pack_id || ""}`.toLowerCase().includes(trimmed))
            .slice(0, 15)
            .map((t) => ({ kind: "mcp" as const, key: `mcp:${t.name}`, tool: t }))
        : [];
    return [...flowHits, ...ifaceHits, ...atomHits, ...skillHits, ...mcpHits];
  }, [trimmed, callableFlows, interfaces, enabledAtoms, hasAiPlugin, skills, mcpTools, onSelectSkill, onSelectMcpTool]);

  useEffect(() => {
    setActiveIdx(0);
  }, [trimmed]);

  const activePluginGroup = useMemo(
    () => pluginGroups.find((g) => g.id === hoveredPlugin) || null,
    [pluginGroups, hoveredPlugin]
  );

  return (
    <div
      style={{ left: `${x}px`, top: `${y}px` }}
      onClick={(e) => e.stopPropagation()}
      className="absolute z-30 w-60 bg-white border border-zinc-200 rounded-xl shadow-2xl shadow-zinc-900/10"
    >
      {/* Top Quick Search Input */}
      <div className="p-2 border-b border-zinc-100 flex items-center gap-2">
        <Search className="w-3.5 h-3.5 text-zinc-400 shrink-0" />
        <input
          autoFocus
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          onKeyDown={(e) => {
            if (!trimmed) return;
            if (e.key === "ArrowDown") {
              e.preventDefault();
              setActiveIdx((i) => (searchResults.length ? (i + 1) % searchResults.length : 0));
            } else if (e.key === "ArrowUp") {
              e.preventDefault();
              setActiveIdx((i) =>
                searchResults.length ? (i - 1 + searchResults.length) % searchResults.length : 0
              );
            } else if (e.key === "Enter" && searchResults[activeIdx]) {
              e.preventDefault();
              const hit = searchResults[activeIdx];
              if (hit.kind === "flow") onSelectFlow(hit.flow);
              else if (hit.kind === "interface") onSelectInterface(hit.ep, hit.col);
              else if (hit.kind === "skill") onSelectSkill?.(hit.skill);
              else if (hit.kind === "mcp") onSelectMcpTool?.(hit.tool);
              else onSelectAtom(hit.atom);
            }
          }}
          placeholder="搜索流程、接口或节点..."
          className="flex-1 text-xs focus:outline-none min-w-0"
        />
        <button
          type="button"
          onClick={onClose}
          className="p-0.5 rounded hover:bg-zinc-100 text-zinc-400 shrink-0"
        >
          <X className="w-3.5 h-3.5" />
        </button>
      </div>

      {/* Mode 1: Instant Search Results when typing */}
      {trimmed ? (
        <div className="max-h-72 overflow-y-auto p-1.5 space-y-0.5">
          {searchResults.length === 0 ? (
            <div className="py-5 text-center text-xs text-zinc-400">未找到匹配项</div>
          ) : (
            searchResults.map((hit, idx) => {
              const active = idx === activeIdx;
              if (hit.kind === "flow") {
                return (
                  <button
                    key={hit.key}
                    type="button"
                    onMouseEnter={() => setActiveIdx(idx)}
                    onClick={() => onSelectFlow(hit.flow)}
                    className={`w-full text-left px-2.5 py-1.5 rounded-lg flex items-center gap-2 ${
                      active ? "bg-indigo-50 ring-1 ring-indigo-200" : "hover:bg-zinc-50"
                    }`}
                  >
                    <GitBranch className="w-3.5 h-3.5 text-indigo-600 shrink-0" />
                    <div className="min-w-0 flex-1">
                      <div className="text-xs font-medium text-zinc-800 truncate">{hit.flow.name}</div>
                      <div className="text-[10px] font-mono text-indigo-500 truncate">
                        {hit.flow.id}.yaml
                      </div>
                    </div>
                  </button>
                );
              }
              if (hit.kind === "interface") {
                return (
                  <button
                    key={hit.key}
                    type="button"
                    onMouseEnter={() => setActiveIdx(idx)}
                    onClick={() => onSelectInterface(hit.ep, hit.col)}
                    className={`w-full text-left px-2.5 py-1.5 rounded-lg flex items-center gap-2 ${
                      active ? "bg-sky-50 ring-1 ring-sky-200" : "hover:bg-zinc-50"
                    }`}
                  >
                    <span
                      className={`px-1 py-0.5 rounded border text-[9px] font-mono font-semibold shrink-0 ${methodBadgeClass(
                        hit.ep.method
                      )}`}
                    >
                      {hit.ep.method}
                    </span>
                    <div className="min-w-0 flex-1">
                      <div className="text-xs font-medium text-zinc-800 truncate">
                        {hit.ep.summary || hit.ep.path}
                      </div>
                      <div className="text-[10px] font-mono text-zinc-400 truncate">
                        {hit.ep.path}
                      </div>
                    </div>
                  </button>
                );
              }
              if (hit.kind === "skill") {
                return (
                  <button
                    key={hit.key}
                    type="button"
                    onMouseEnter={() => setActiveIdx(idx)}
                    onClick={() => onSelectSkill?.(hit.skill)}
                    className={`w-full text-left px-2.5 py-1.5 rounded-lg flex items-center gap-2 ${
                      active ? "bg-violet-50 ring-1 ring-violet-200" : "hover:bg-zinc-50"
                    }`}
                  >
                    <Sparkles className="w-3.5 h-3.5 text-violet-600 shrink-0" />
                    <div className="min-w-0 flex-1">
                      <div className="text-xs font-medium text-zinc-800 truncate">{hit.skill.name}</div>
                      <div className="text-[10px] text-zinc-400 truncate">
                        Skill · {hit.skill.pack_id || "core"}
                        {hit.skill.description ? ` · ${hit.skill.description}` : ""}
                      </div>
                    </div>
                  </button>
                );
              }
              if (hit.kind === "mcp") {
                return (
                  <button
                    key={hit.key}
                    type="button"
                    onMouseEnter={() => setActiveIdx(idx)}
                    onClick={() => onSelectMcpTool?.(hit.tool)}
                    className={`w-full text-left px-2.5 py-1.5 rounded-lg flex items-center gap-2 ${
                      active ? "bg-emerald-50 ring-1 ring-emerald-200" : "hover:bg-zinc-50"
                    }`}
                  >
                    <Puzzle className="w-3.5 h-3.5 text-emerald-600 shrink-0" />
                    <div className="min-w-0 flex-1">
                      <div className="text-xs font-medium text-zinc-800 truncate">{hit.tool.name}</div>
                      <div className="text-[10px] text-zinc-400 truncate">
                        MCP · {hit.tool.pack_id || "plugin"}
                        {hit.tool.description ? ` · ${hit.tool.description}` : ""}
                      </div>
                    </div>
                  </button>
                );
              }
              return (
                <button
                  key={hit.key}
                  type="button"
                  onMouseEnter={() => setActiveIdx(idx)}
                  onClick={() => onSelectAtom(hit.atom)}
                  className={`w-full text-left px-2.5 py-1.5 rounded-lg flex items-center gap-2 ${
                    active ? "bg-zinc-100 ring-1 ring-zinc-200" : "hover:bg-zinc-50"
                  }`}
                >
                  <span
                    className="w-2 h-2 rounded-full shrink-0"
                    style={{ backgroundColor: hit.atom.color || "#3b82f6" }}
                  />
                  <div className="min-w-0 flex-1">
                    <div className="text-xs font-medium text-zinc-800 truncate">{hit.atom.label}</div>
                    <div className="text-[10px] font-mono text-zinc-400 truncate">
                      {hit.atom.action}
                    </div>
                  </div>
                </button>
              );
            })
          )}
        </div>
      ) : (
        /* Mode 2: Cascading Hover Tree (添加流程 / 添加节点) */
        <div className="py-1.5 space-y-0.5">
          {/* Root 3: 添加节点 (grouped by plugin pack) */}
          <div
            className="relative"
            onMouseEnter={() => {
              setHoveredRoot("nodes");
              setHoveredInterfaceCol(null);
            }}
          >
            <div
              className={`mx-1.5 px-2.5 py-2 rounded-lg flex items-center justify-between gap-2 text-xs cursor-default transition-colors ${
                hoveredRoot === "nodes"
                  ? "bg-zinc-100 text-zinc-900 font-medium"
                  : "text-zinc-800 hover:bg-zinc-100"
              }`}
            >
              <span className="inline-flex items-center gap-2">
                <Puzzle className="w-3.5 h-3.5 text-zinc-600" />
                <span>添加节点</span>
              </span>
              <span className="inline-flex items-center gap-1 text-[10px] text-zinc-400">
                {enabledAtoms.length}
                <ChevronRight className="w-3.5 h-3.5" />
              </span>
            </div>

            {hoveredRoot === "nodes" && (
              <div className={`absolute top-0 z-40 ${flipLeft ? "right-full pr-1" : "left-full pl-1"}`}>
                <div className="relative w-52 bg-white border border-zinc-200 rounded-xl shadow-xl shadow-zinc-900/10 py-1.5">
                  {pluginGroups.map((grp) => {
                    const active = hoveredPlugin === grp.id;
                    return (
                      <div
                        key={grp.id}
                        className="relative"
                        onMouseEnter={() => setHoveredPlugin(grp.id)}
                      >
                        <div
                          className={`mx-1.5 px-2.5 py-1.5 rounded-lg flex items-center justify-between gap-2 text-xs cursor-default transition-colors ${
                            active
                              ? "bg-zinc-100 text-zinc-900 font-medium"
                              : "text-zinc-700 hover:bg-zinc-100"
                          }`}
                        >
                          <span className="inline-flex items-center gap-2 min-w-0">
                            {grp.isCustom ? (
                              <Sparkles className="w-3.5 h-3.5 text-amber-500 shrink-0" />
                            ) : (
                              <Puzzle className="w-3.5 h-3.5 text-zinc-400 shrink-0" />
                            )}
                            <span className="truncate">{grp.label}</span>
                          </span>
                          <span className="inline-flex items-center gap-1 text-[10px] text-zinc-400 shrink-0">
                            {grp.atoms.length}
                            <ChevronRight className="w-3.5 h-3.5" />
                          </span>
                        </div>

                        {active && activePluginGroup && (
                          <div className={`absolute top-0 z-50 ${flipLeft ? "right-full pr-1" : "left-full pl-1"}`}>
                            <div className="w-64 max-h-80 overflow-y-auto bg-white border border-zinc-200 rounded-xl shadow-xl shadow-zinc-900/10 p-1.5 space-y-0.5">
                              {activePluginGroup.atoms.map((a) => (
                                <button
                                  key={a.action}
                                  type="button"
                                  onClick={() => onSelectAtom(a)}
                                  className="w-full text-left px-2.5 py-1.5 rounded-lg hover:bg-zinc-100 flex items-center gap-2 transition-colors"
                                >
                                  <span
                                    className="w-2 h-2 rounded-full shrink-0"
                                    style={{ backgroundColor: a.color || "#3b82f6" }}
                                  />
                                  <div className="min-w-0 flex-1">
                                    <div className="text-xs font-medium text-zinc-800 truncate">
                                      {a.label}
                                    </div>
                                    <div className="text-[10px] font-mono text-zinc-400 truncate">
                                      {a.action}
                                    </div>
                                  </div>
                                </button>
                              ))}
                            </div>
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              </div>
            )}
          </div>

          {/* Root 1: 添加流程 (grouped by folder hierarchy) */}
          <div
            className="relative"
            onMouseEnter={() => {
              setHoveredRoot("flows");
              setHoveredPlugin(null);
            }}
          >
            <div
              className={`mx-1.5 px-2.5 py-2 rounded-lg flex items-center justify-between gap-2 text-xs cursor-default transition-colors ${
                hoveredRoot === "flows"
                  ? "bg-indigo-50 text-indigo-700 font-medium"
                  : "text-zinc-800 hover:bg-zinc-100"
              }`}
            >
              <span className="inline-flex items-center gap-2">
                <GitBranch className="w-3.5 h-3.5 text-indigo-600" />
                <span>添加流程</span>
              </span>
              <span className="inline-flex items-center gap-1 text-[10px] text-zinc-400">
                {callableFlows.length}
                <ChevronRight className="w-3.5 h-3.5" />
              </span>
            </div>

            {hoveredRoot === "flows" && (
              <div className={`absolute top-0 z-40 ${flipLeft ? "right-full pr-1" : "left-full pl-1"}`}>
                <FlowFolderCascade node={flowTree} flipLeft={flipLeft} onSelectFlow={onSelectFlow} />
              </div>
            )}
          </div>

          {/* Root 2: 添加接口 (grouped by interfaces/ collection) */}
          <div
            className="relative"
            onMouseEnter={() => {
              setHoveredRoot("interfaces");
              setHoveredPlugin(null);
            }}
          >
            <div
              className={`mx-1.5 px-2.5 py-2 rounded-lg flex items-center justify-between gap-2 text-xs cursor-default transition-colors ${
                hoveredRoot === "interfaces"
                  ? "bg-sky-50 text-sky-700 font-medium"
                  : "text-zinc-800 hover:bg-zinc-100"
              }`}
            >
              <span className="inline-flex items-center gap-2">
                <Globe className="w-3.5 h-3.5 text-sky-600" />
                <span>添加接口</span>
              </span>
              <span className="inline-flex items-center gap-1 text-[10px] text-zinc-400">
                {totalEndpoints}
                <ChevronRight className="w-3.5 h-3.5" />
              </span>
            </div>

            {hoveredRoot === "interfaces" && (
              <div className={`absolute top-0 z-40 ${flipLeft ? "right-full pr-1" : "left-full pl-1"}`}>
                <div className="relative w-56 bg-white border border-zinc-200 rounded-xl shadow-xl shadow-zinc-900/10 py-1.5">
                  {interfaces.length === 0 ? (
                    <div className="px-3 py-2.5 text-[11px] text-zinc-400 leading-relaxed">
                      暂无接口库定义
                      <div className="text-[10px] text-zinc-400/80 mt-0.5">
                        可将 OpenAPI JSON/YAML 放入项目 interfaces/ 目录
                      </div>
                    </div>
                  ) : (
                    interfaces.map((col) => {
                      const active = hoveredInterfaceCol === col.name;
                      const eps = col.endpoints || [];
                      return (
                        <div
                          key={col.name}
                          className="relative"
                          onMouseEnter={() => setHoveredInterfaceCol(col.name)}
                        >
                          <div
                            className={`mx-1.5 px-2.5 py-1.5 rounded-lg flex items-center justify-between gap-2 text-xs cursor-default transition-colors ${
                              active
                                ? "bg-sky-50 text-sky-700 font-medium"
                                : "text-zinc-700 hover:bg-zinc-100"
                            }`}
                          >
                            <span className="inline-flex items-center gap-2 min-w-0">
                              <Globe className="w-3.5 h-3.5 text-sky-500 shrink-0" />
                              <span className="truncate">{col.title || col.name}</span>
                            </span>
                            <span className="inline-flex items-center gap-1 text-[10px] text-zinc-400 shrink-0">
                              {eps.length}
                              <ChevronRight className="w-3.5 h-3.5" />
                            </span>
                          </div>

                          {active && (
                            <div className={`absolute top-0 z-50 ${flipLeft ? "right-full pr-1" : "left-full pl-1"}`}>
                              <div className="w-72 max-h-80 overflow-y-auto bg-white border border-zinc-200 rounded-xl shadow-xl shadow-zinc-900/10 p-1.5 space-y-0.5">
                                {eps.length === 0 ? (
                                  <div className="px-3 py-2 text-xs text-zinc-400">该接口集暂无端点</div>
                                ) : (
                                  eps.map((ep, idx) => (
                                    <button
                                      key={`${ep.method}_${ep.path}_${idx}`}
                                      type="button"
                                      onClick={() => onSelectInterface(ep, col)}
                                      className="w-full text-left px-2.5 py-1.5 rounded-lg hover:bg-sky-50/70 flex items-center gap-2 transition-colors"
                                    >
                                      <span
                                        className={`px-1.5 py-0.5 rounded border text-[9px] font-mono font-semibold shrink-0 ${methodBadgeClass(
                                          ep.method
                                        )}`}
                                      >
                                        {ep.method}
                                      </span>
                                      <div className="min-w-0 flex-1">
                                        <div className="text-xs font-medium text-zinc-800 truncate">
                                          {ep.summary || ep.path}
                                        </div>
                                        <div className="text-[10px] font-mono text-zinc-400 truncate">
                                          {ep.path}
                                        </div>
                                      </div>
                                    </button>
                                  ))
                                )}
                              </div>
                            </div>
                          )}
                        </div>
                      );
                    })
                  )}
                </div>
              </div>
            )}
          </div>

          {/* Root 4: MCP / Skills (auto-exposed when AI plugins are enabled) */}
          {hasAiPlugin && (onSelectSkill || onSelectMcpTool) && (
            <div
              className="relative"
              onMouseEnter={() => {
                setHoveredRoot("ai_assets");
                setHoveredPlugin(null);
                setHoveredInterfaceCol(null);
                setHoveredSkillPack(null);
                setHoveredMcpPack(null);
              }}
            >
              <div
                className={`mx-1.5 px-2.5 py-2 rounded-lg flex items-center justify-between gap-2 text-xs cursor-default transition-colors ${
                  hoveredRoot === "ai_assets"
                    ? "bg-violet-50 text-violet-700 font-medium"
                    : "text-zinc-800 hover:bg-zinc-100"
                }`}
              >
                <span className="inline-flex items-center gap-2">
                  <Sparkles className="w-3.5 h-3.5 text-violet-600" />
                  <span>MCP / Skills</span>
                </span>
                <span className="inline-flex items-center gap-1 text-[10px] text-zinc-400">
                  {skills.length + mcpTools.length}
                  <ChevronRight className="w-3.5 h-3.5" />
                </span>
              </div>

              {hoveredRoot === "ai_assets" && (
                <div className={`absolute top-0 z-40 ${flipLeft ? "right-full pr-1" : "left-full pl-1"}`}>
                  <div className="relative w-60 bg-white border border-zinc-200 rounded-xl shadow-xl shadow-zinc-900/10 py-1.5">
                    {/* Sub-group 1: Skills (grouped by plugin pack) */}
                    <div
                      className="relative"
                      onMouseEnter={() => {
                        setHoveredAiGroup("skills");
                        setHoveredSkillPack(null);
                      }}
                    >
                      <div
                        className={`mx-1.5 px-2.5 py-1.5 rounded-lg flex items-center justify-between gap-2 text-xs cursor-default transition-colors ${
                          hoveredAiGroup === "skills"
                            ? "bg-violet-50 text-violet-700 font-medium"
                            : "text-zinc-700 hover:bg-zinc-100"
                        }`}
                      >
                        <span className="inline-flex items-center gap-2 min-w-0">
                          <Sparkles className="w-3.5 h-3.5 text-violet-500 shrink-0" />
                          <span className="truncate">Skills (AI 技能)</span>
                        </span>
                        <span className="inline-flex items-center gap-1 text-[10px] text-zinc-400 shrink-0">
                          {skills.length}
                          <ChevronRight className="w-3.5 h-3.5" />
                        </span>
                      </div>

                      {hoveredAiGroup === "skills" && (
                        <div className={`absolute top-0 z-50 ${flipLeft ? "right-full pr-1" : "left-full pl-1"}`}>
                          <div className="relative w-60 bg-white border border-zinc-200 rounded-xl shadow-xl shadow-zinc-900/10 py-1.5">
                            {skillGroups.length === 0 ? (
                              <div className="px-3 py-2.5 text-[11px] text-zinc-500 leading-relaxed whitespace-normal break-words">
                                暂无可用 Skill
                              </div>
                            ) : (
                              skillGroups.map((grp) => {
                                const packActive = hoveredSkillPack === grp.id;
                                return (
                                  <div
                                    key={grp.id}
                                    className="relative"
                                    onMouseEnter={() => setHoveredSkillPack(grp.id)}
                                  >
                                    <div
                                      className={`mx-1.5 px-2.5 py-1.5 rounded-lg flex items-center justify-between gap-2 text-xs cursor-default transition-colors ${
                                        packActive
                                          ? "bg-violet-50 text-violet-700 font-medium"
                                          : "text-zinc-700 hover:bg-zinc-100"
                                      }`}
                                    >
                                      <span className="inline-flex items-center gap-2 min-w-0">
                                        <Puzzle className="w-3.5 h-3.5 text-zinc-400 shrink-0" />
                                        <span className="truncate">{grp.label}</span>
                                      </span>
                                      <span className="inline-flex items-center gap-1 text-[10px] text-zinc-400 shrink-0">
                                        {grp.items.length}
                                        <ChevronRight className="w-3.5 h-3.5" />
                                      </span>
                                    </div>
                                    {packActive && (
                                      <div className={`absolute top-0 z-50 ${flipLeft ? "right-full pr-1" : "left-full pl-1"}`}>
                                        <div className="w-80 max-h-80 overflow-y-auto bg-white border border-zinc-200 rounded-xl shadow-xl shadow-zinc-900/10 p-1.5 space-y-0.5">
                                          {grp.items.map((sk) => (
                                            <button
                                              key={sk.name}
                                              type="button"
                                              onClick={() => onSelectSkill?.(sk)}
                                              className="w-full text-left px-2.5 py-1.5 rounded-lg hover:bg-violet-50/70 flex items-start gap-2 transition-colors"
                                            >
                                              <Sparkles className="w-3.5 h-3.5 text-violet-500 shrink-0 mt-0.5" />
                                              <div className="min-w-0 flex-1">
                                                <div className="text-xs font-medium text-zinc-800 break-all">
                                                  {sk.name}
                                                </div>
                                                {sk.description && (
                                                  <div className="text-[10px] text-zinc-500 leading-relaxed whitespace-normal break-words mt-0.5">
                                                    {sk.description}
                                                  </div>
                                                )}
                                              </div>
                                            </button>
                                          ))}
                                        </div>
                                      </div>
                                    )}
                                  </div>
                                );
                              })
                            )}
                          </div>
                        </div>
                      )}
                    </div>

                    {/* Sub-group 2: MCP Tools (grouped by plugin pack) */}
                    <div
                      className="relative"
                      onMouseEnter={() => {
                        setHoveredAiGroup("mcp");
                        setHoveredMcpPack(null);
                      }}
                    >
                      <div
                        className={`mx-1.5 px-2.5 py-1.5 rounded-lg flex items-center justify-between gap-2 text-xs cursor-default transition-colors ${
                          hoveredAiGroup === "mcp"
                            ? "bg-emerald-50 text-emerald-700 font-medium"
                            : "text-zinc-700 hover:bg-zinc-100"
                        }`}
                      >
                        <span className="inline-flex items-center gap-2 min-w-0">
                          <Puzzle className="w-3.5 h-3.5 text-emerald-600 shrink-0" />
                          <span className="truncate">MCP 工具</span>
                        </span>
                        <span className="inline-flex items-center gap-1 text-[10px] text-zinc-400 shrink-0">
                          {mcpTools.length}
                          <ChevronRight className="w-3.5 h-3.5" />
                        </span>
                      </div>

                      {hoveredAiGroup === "mcp" && (
                        <div className={`absolute top-0 z-50 ${flipLeft ? "right-full pr-1" : "left-full pl-1"}`}>
                          <div className="relative w-80 bg-white border border-zinc-200 rounded-xl shadow-xl shadow-zinc-900/10 py-1.5">
                            {mcpGroups.length === 0 ? (
                              <div className="px-3.5 py-2.5 text-[11px] text-zinc-500 leading-relaxed whitespace-normal break-words">
                                已启用插件暂无自定义 MCP 工具
                              </div>
                            ) : (
                              mcpGroups.map((grp) => {
                                const packActive = hoveredMcpPack === grp.id;
                                return (
                                  <div
                                    key={grp.id}
                                    className="relative"
                                    onMouseEnter={() => setHoveredMcpPack(grp.id)}
                                  >
                                    <div
                                      className={`mx-1.5 px-2.5 py-1.5 rounded-lg flex items-center justify-between gap-2 text-xs cursor-default transition-colors ${
                                        packActive
                                          ? "bg-emerald-50 text-emerald-700 font-medium"
                                          : "text-zinc-700 hover:bg-zinc-100"
                                      }`}
                                    >
                                      <span className="inline-flex items-center gap-2 min-w-0">
                                        <Puzzle className="w-3.5 h-3.5 text-zinc-400 shrink-0" />
                                        <span className="truncate">{grp.label}</span>
                                      </span>
                                      <span className="inline-flex items-center gap-1 text-[10px] text-zinc-400 shrink-0">
                                        {grp.items.length}
                                        <ChevronRight className="w-3.5 h-3.5" />
                                      </span>
                                    </div>
                                    {packActive && (
                                      <div className={`absolute top-0 z-50 ${flipLeft ? "right-full pr-1" : "left-full pl-1"}`}>
                                        <div className="w-80 max-h-80 overflow-y-auto bg-white border border-zinc-200 rounded-xl shadow-xl shadow-zinc-900/10 p-1.5 space-y-0.5">
                                          {grp.items.map((tool) => (
                                            <button
                                              key={tool.name}
                                              type="button"
                                              onClick={() => onSelectMcpTool?.(tool)}
                                              className="w-full text-left px-2.5 py-1.5 rounded-lg hover:bg-emerald-50/70 flex items-start gap-2 transition-colors"
                                            >
                                              <Puzzle className="w-3.5 h-3.5 text-emerald-600 shrink-0 mt-0.5" />
                                              <div className="min-w-0 flex-1">
                                                <div className="text-xs font-medium font-mono text-zinc-800 break-all">
                                                  {tool.name}
                                                </div>
                                                {tool.description && (
                                                  <div className="text-[10px] text-zinc-500 leading-relaxed whitespace-normal break-words mt-0.5">
                                                    {tool.description}
                                                  </div>
                                                )}
                                              </div>
                                            </button>
                                          ))}
                                        </div>
                                      </div>
                                    )}
                                  </div>
                                );
                              })
                            )}
                          </div>
                        </div>
                      )}
                    </div>
                  </div>
                </div>
              )}
            </div>
          )}

          {(onChangeFlowMode || onOpenFlowSettings) && (
            <>
              <div className="my-1 border-t border-zinc-100" />
              {onChangeFlowMode && (
                <div
                  className="relative"
                  onMouseEnter={() => {
                    setHoveredRoot("mode");
                    setHoveredPlugin(null);
                    setHoveredInterfaceCol(null);
                  }}
                >
                  <div
                    className={`mx-1.5 px-2.5 py-2 rounded-lg flex items-center justify-between gap-2 text-xs cursor-default transition-colors ${
                      hoveredRoot === "mode"
                        ? "bg-sky-50 text-sky-700 font-medium"
                        : "text-zinc-800 hover:bg-zinc-100"
                    }`}
                  >
                    <span className="inline-flex items-center gap-2">
                      <Layers className="w-3.5 h-3.5 text-sky-600" />
                      <span>运行模式</span>
                    </span>
                    <span className="inline-flex items-center gap-1 text-[10px] font-mono text-zinc-400">
                      <span className="px-1.5 py-0.5 rounded bg-zinc-100 text-zinc-600">
                        {flowMode || "once"}
                      </span>
                      <ChevronRight className="w-3.5 h-3.5" />
                    </span>
                  </div>

                  {hoveredRoot === "mode" && (
                    <div className={`absolute top-0 z-40 ${flipLeft ? "right-full pr-1" : "left-full pl-1"}`}>
                      <div className="w-56 bg-white border border-zinc-200 rounded-xl shadow-xl shadow-zinc-900/10 p-1.5 space-y-0.5">
                        {(
                          [
                            {
                              id: "once" as const,
                              title: "单次执行",
                              badge: "once",
                              desc: "标准单次运行整条流程",
                            },
                            {
                              id: "dataset" as const,
                              title: "数据表驱动",
                              badge: "dataset",
                              desc: "按 CSV / JSON / YAML / XLSX 逐行迭代",
                            },
                            {
                              id: "repeat" as const,
                              title: "重复执行",
                              badge: "repeat",
                              desc: "按指定次数与间隔循环压测",
                            },
                          ] as const
                        ).map((opt) => {
                          const isCur = (flowMode || "once") === opt.id;
                          return (
                            <button
                              key={opt.id}
                              type="button"
                              onClick={() => onChangeFlowMode(opt.id)}
                              className={`w-full text-left px-2.5 py-1.5 rounded-lg flex items-start gap-2 transition-colors ${
                                isCur
                                  ? "bg-sky-50/90 text-sky-900"
                                  : "hover:bg-zinc-100 text-zinc-800"
                              }`}
                            >
                              <span className="w-3.5 h-3.5 mt-0.5 shrink-0 flex items-center justify-center">
                                {isCur && <Check className="w-3.5 h-3.5 text-sky-600" />}
                              </span>
                              <div className="min-w-0 flex-1">
                                <div className="flex items-center justify-between gap-1">
                                  <span className="text-xs font-medium">{opt.title}</span>
                                  <span className="text-[10px] font-mono text-zinc-400">
                                    {opt.badge}
                                  </span>
                                </div>
                                <div className="text-[10px] text-zinc-500 mt-0.5">{opt.desc}</div>
                              </div>
                            </button>
                          );
                        })}
                      </div>
                    </div>
                  )}
                </div>
              )}

              {onOpenFlowSettings && (
                <button
                  type="button"
                  onMouseEnter={() => {
                    setHoveredRoot(null);
                    setHoveredPlugin(null);
                    setHoveredInterfaceCol(null);
                  }}
                  onClick={onOpenFlowSettings}
                  className="w-[calc(100%-12px)] mx-1.5 px-2.5 py-2 rounded-lg text-left text-xs text-zinc-800 hover:bg-zinc-100 flex items-center justify-between gap-2 transition-colors"
                >
                  <span className="inline-flex items-center gap-2">
                    <SlidersHorizontal className="w-3.5 h-3.5 text-zinc-500" />
                    <span>流程设置</span>
                  </span>
                  {flowSettingsShortcut && (
                    <span className="text-[10px] font-mono text-zinc-400">
                      {flowSettingsShortcut}
                    </span>
                  )}
                </button>
              )}
            </>
          )}
        </div>
      )}
    </div>
  );
};
