import React, { useEffect, useMemo, useState } from "react";
import {
  ArrowUpRight,
  ChevronDown,
  ChevronRight,
  Copy,
  CornerDownRight,
  Download,
  FileCode2,
  FilePlus2,
  Folder,
  FolderOpen,
  FolderPlus,
  GitBranch,
  Layers,
  MessageSquare,
  Pencil,
  Plus,
  RefreshCw,
  Settings2,
  Sparkles,
  Trash2,
  Upload,
} from "lucide-react";
import { FlowListItem, HarnessSessionSummary, ProjectSummary, ProjectTree, ScriptSummary } from "../api";
import { Select } from "./Select";

interface FolderNode {
  name: string;
  path: string;
  children: Map<string, FolderNode>;
  flows: FlowListItem[];
}

function buildFlowTree(flows: FlowListItem[], folders: string[]): FolderNode {
  const root: FolderNode = { name: "flows", path: "", children: new Map(), flows: [] };

  const ensureFolder = (folderPath: string): FolderNode => {
    const clean = folderPath.replace(/^\/+|\/+$/g, "");
    if (!clean) return root;
    const parts = clean.split("/").filter(Boolean);
    let cur = root;
    let acc = "";
    for (const part of parts) {
      acc = acc ? `${acc}/${part}` : part;
      let next = cur.children.get(part);
      if (!next) {
        next = { name: part, path: acc, children: new Map(), flows: [] };
        cur.children.set(part, next);
      }
      cur = next;
    }
    return cur;
  };

  for (const f of folders || []) {
    const parts = f.replace(/^\/+|\/+$/g, "").split("/").filter(Boolean);
    if (parts.some((seg) => seg.startsWith("."))) continue;
    ensureFolder(f);
  }
  for (const flow of flows || []) {
    const folder =
      flow.folder ?? (flow.id.includes("/") ? flow.id.slice(0, flow.id.lastIndexOf("/")) : "");
    if (folder.split("/").some((seg) => seg.startsWith("."))) continue;
    const target = ensureFolder(folder);
    target.flows.push(flow);
  }
  return root;
}


interface ScriptFolderNode {
  name: string;
  path: string;
  folders: ScriptFolderNode[];
  scripts: ScriptSummary[];
}

function buildScriptTree(scripts: ScriptSummary[], folders: string[]): ScriptFolderNode {
  const root: ScriptFolderNode = { name: "", path: "", folders: [], scripts: [] };
  const folderMap = new Map<string, ScriptFolderNode>([["", root]]);

  const ensureFolder = (folderPath: string): ScriptFolderNode => {
    const clean = folderPath.replace(/^\/+|\/+$/g, "");
    if (!clean) return root;
    const existing = folderMap.get(clean);
    if (existing) return existing;
    const parts = clean.split("/");
    let curPath = "";
    let parent = root;
    for (const part of parts) {
      curPath = curPath ? `${curPath}/${part}` : part;
      let node = folderMap.get(curPath);
      if (!node) {
        node = { name: part, path: curPath, folders: [], scripts: [] };
        folderMap.set(curPath, node);
        parent.folders.push(node);
      }
      parent = node;
    }
    return parent;
  };

  for (const f of folders || []) ensureFolder(f);
  for (const sc of scripts || []) {
    const folder =
      sc.folder ?? (sc.name.includes("/") ? sc.name.slice(0, sc.name.lastIndexOf("/")) : "");
    const target = ensureFolder(folder);
    target.scripts.push(sc);
  }
  return root;
}

type ContextTarget =
  | { type: "flows_root" }
  | { type: "flow_folder"; path: string }
  | { type: "flow"; flow: FlowListItem }
  | { type: "scripts_root" }
  | { type: "script_folder"; path: string }
  | { type: "script"; script: ScriptSummary }
  | { type: "envs_root" }
  | { type: "env"; name: string }
  | { type: "session"; session: HarnessSessionSummary }
  | { type: "session_flow"; flowId: string; flowName: string };

interface ContextMenuState {
  x: number;
  y: number;
  target: ContextTarget;
}

export interface ExplorerSidebarProps {
  width: number;
  projects: ProjectSummary[];
  projectId: string;
  onSelectProject: (id: string) => void;
  tree: ProjectTree | null;
  activeTabKey: string;
  activeFlowId: string | null;
  activeRunEnv: string;
  onOpenFlow: (flowId: string) => void;
  onNewFlowSession?: (flowId: string) => void;
  onOpenScript: (scriptName: string) => void;
  onOpenEnv: (envName: string) => void;
  harnessEnabled?: boolean;
  activeSessionId?: string | null;
  onOpenSession?: (session: HarnessSessionSummary) => void;
  onInsertSubflow?: (flow: FlowListItem) => void;
  onCreateFlow: (folder?: string) => void;
  onCreateScript: (prefix?: string) => void;
  onCreateFolder: (prefix?: string) => void;
  onCreateScriptFolder: (prefix?: string) => void;
  onCreateEnv: () => void;
  onRenameItem: (kind: "flow" | "script" | "env" | "session", oldId: string) => void;
  onDeleteItem: (kind: "flow" | "script" | "env" | "session", id: string) => void;
  onDeleteFolder: (kind: "flow_folder" | "script_folder", path: string) => void;
  onImportBundle?: (file: File) => void;
  onExportBundle?: (flowId: string) => void;
  onRefresh: () => void;
}

export const ExplorerSidebar: React.FC<ExplorerSidebarProps> = ({
  width,
  projects,
  projectId,
  onSelectProject,
  tree,
  activeTabKey,
  activeFlowId,
  activeRunEnv,
  onOpenFlow,
  onNewFlowSession,
  onOpenScript,
  onOpenEnv,
  harnessEnabled = false,
  activeSessionId = null,
  onOpenSession,
  onInsertSubflow,
  onCreateFlow,
  onCreateScript,
  onCreateFolder,
  onCreateScriptFolder,
  onCreateEnv,
  onRenameItem,
  onDeleteItem,
  onDeleteFolder,
  onImportBundle,
  onExportBundle,
  onRefresh,
}) => {
  const [expanded, setExpanded] = useState<Record<string, boolean>>({
    "root:flows": true,
    "root:sessions": true,
    "root:scripts": true,
    "root:envs": true,
  });
  const [menu, setMenu] = useState<ContextMenuState | null>(null);

  useEffect(() => {
    if (!menu) return;
    const close = () => setMenu(null);
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setMenu(null);
    };
    window.addEventListener("click", close);
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("click", close);
      window.removeEventListener("keydown", onKey);
    };
  }, [menu]);

  const openMenu = (e: React.MouseEvent, target: ContextTarget) => {
    e.preventDefault();
    e.stopPropagation();
    const x = Math.min(e.clientX, window.innerWidth - 200);
    const y = Math.min(e.clientY, window.innerHeight - 280);
    setMenu({ x, y, target });
  };

  const copyText = (text: string) => {
    if (navigator.clipboard?.writeText) {
      navigator.clipboard.writeText(text).catch(() => {});
    }
    setMenu(null);
  };

  const flowRoot = useMemo(
    () => buildFlowTree(tree?.flows || [], tree?.flow_folders || []),
    [tree]
  );
  const scriptRoot = useMemo(
    () => buildScriptTree(tree?.scripts || [], tree?.script_folders || []),
    [tree]
  );

  const isExpanded = (key: string, defaultOpen = true) =>
    expanded[key] !== undefined ? expanded[key] : defaultOpen;

  const toggle = (key: string, defaultOpen = true) => {
    setExpanded((prev) => ({
      ...prev,
      [key]: !(prev[key] !== undefined ? prev[key] : defaultOpen),
    }));
  };

  const renderFlowFolder = (node: FolderNode, depth: number) => {
    const sortedFolders = Array.from(node.children.values()).sort((a, b) =>
      a.name.localeCompare(b.name)
    );
    const sortedFlows = [...node.flows].sort((a, b) => a.id.localeCompare(b.id));

    return (
      <>
        {sortedFolders.map((sub) => {
          const k = `dir:${sub.path}`;
          const open = isExpanded(k, true);
          return (
            <div key={k}>
              <div
                onClick={() => toggle(k, true)}
                onContextMenu={(e) => openMenu(e, { type: "flow_folder", path: sub.path })}
                style={{ paddingLeft: `${depth * 14 + 8}px` }}
                className="group flex items-center gap-1.5 pr-2 py-1 text-[12px] text-zinc-700 hover:bg-zinc-100 cursor-pointer select-none rounded-sm"
              >
                {open ? (
                  <ChevronDown className="w-3.5 h-3.5 text-zinc-400 shrink-0" />
                ) : (
                  <ChevronRight className="w-3.5 h-3.5 text-zinc-400 shrink-0" />
                )}
                {open ? (
                  <FolderOpen className="w-3.5 h-3.5 text-amber-500 shrink-0" />
                ) : (
                  <Folder className="w-3.5 h-3.5 text-amber-500 shrink-0" />
                )}
                <span className="truncate font-medium flex-1">{sub.name}</span>
                <button
                  type="button"
                  title={`在 ${sub.path}/ 中新建流程`}
                  onClick={(e) => {
                    e.stopPropagation();
                    onCreateFlow(sub.path);
                  }}
                  className="opacity-0 group-hover:opacity-100 p-0.5 rounded hover:bg-zinc-200 text-zinc-500"
                >
                  <Plus className="w-3 h-3" />
                </button>
              </div>
              {open && renderFlowFolder(sub, depth + 1)}
            </div>
          );
        })}

        {sortedFlows.map((flow) => {
          const tabKey = `flow:${flow.id}`;
          const isActive = activeTabKey === tabKey && !activeSessionId;
          const baseName = flow.id.includes("/")
            ? flow.id.slice(flow.id.lastIndexOf("/") + 1)
            : flow.id;
          const desc = String(flow.description || "").trim();
          const isRecommended =
            desc.startsWith("推荐入门") || flow.id === "base_harness/coding_harness_showcase";
          const canCall = Boolean(activeFlowId && activeFlowId !== flow.id && onInsertSubflow);
          return (
            <div
              key={tabKey}
              draggable
              onDragStart={(e) => {
                e.dataTransfer.setData(
                  "application/x-wirek-flow",
                  JSON.stringify({ id: flow.id, name: flow.id })
                );
                e.dataTransfer.effectAllowed = "copy";
              }}
              onClick={() => onOpenFlow(flow.id)}
              onContextMenu={(e) => openMenu(e, { type: "flow", flow })}
              style={{ paddingLeft: `${depth * 14 + 22}px` }}
              title={`${desc ? `${desc}\n` : ""}flows/${flow.id}.yaml\n右键更多操作 · 拖拽到画布可作为子流程调用`}
              className={`group flex items-center gap-1.5 pr-2 py-1 text-[12px] cursor-pointer select-none rounded-sm transition-colors ${
                isActive
                  ? "bg-zinc-200/75 text-zinc-900 font-medium"
                  : "text-zinc-700 hover:bg-zinc-100"
              }`}
            >
              <GitBranch
                className={`w-3.5 h-3.5 shrink-0 ${isActive ? "text-zinc-900" : "text-blue-500"}`}
              />
              <span className="truncate flex-1">
                {baseName}
                <span className="text-zinc-400 font-normal">.yaml</span>
              </span>
              {isRecommended && !canCall && (
                <span className="px-1 py-0 text-[9px] rounded bg-emerald-50 text-emerald-700 border border-emerald-200/80 font-medium shrink-0">
                  推荐
                </span>
              )}
              {canCall && (
                <button
                  type="button"
                  title={`在当前画布中调用 ${flow.id}`}
                  onClick={(e) => {
                    e.stopPropagation();
                    onInsertSubflow?.(flow);
                  }}
                  className="opacity-0 group-hover:opacity-100 px-1.5 py-0.5 text-[10px] rounded bg-indigo-100 text-indigo-700 hover:bg-indigo-200 font-medium shrink-0"
                >
                  + 调用
                </button>
              )}
            </div>
          );
        })}
      </>
    );
  };

  const renderScriptItem = (sc: ScriptSummary, depth = 1) => {
    const tabKey = `script:${sc.name}`;
    const isActive = activeTabKey === tabKey;
    const expandKey = `script-actions:${sc.name}`;
    const hasActions = (sc.actions?.length || 0) > 0;
    const open = isExpanded(expandKey, false);

    return (
      <div key={tabKey}>
        <div
          onClick={() => onOpenScript(sc.name)}
          onContextMenu={(e) => openMenu(e, { type: "script", script: sc })}
          style={{ paddingLeft: `${depth * 14 + 8}px` }}
          className={`group flex items-center gap-1.5 pr-2 py-1 text-[12px] cursor-pointer select-none rounded-sm transition-colors ${
            isActive
              ? "bg-zinc-200/75 text-zinc-900 font-medium"
              : "text-zinc-700 hover:bg-zinc-100"
          }`}
        >
          {hasActions ? (
            <button
              type="button"
              onClick={(e) => {
                e.stopPropagation();
                toggle(expandKey, false);
              }}
              className="p-0 text-zinc-400 hover:text-zinc-600 shrink-0"
            >
              {open ? <ChevronDown className="w-3.5 h-3.5" /> : <ChevronRight className="w-3.5 h-3.5" />}
            </button>
          ) : (
            <span className="w-3.5 shrink-0" />
          )}
          <FileCode2
            className={`w-3.5 h-3.5 shrink-0 ${
              sc.syntax_error
                ? "text-rose-500"
                : isActive
                ? "text-zinc-900"
                : sc.language === "shell"
                ? "text-teal-600"
                : sc.language === "javascript"
                ? "text-yellow-600"
                : sc.language === "powershell" || sc.language === "batch"
                ? "text-sky-600"
                : "text-amber-600"
            }`}
          />
          <span className="truncate flex-1">{sc.filename}</span>
          {hasActions && (
            <span className="px-1.5 py-0 text-[10px] rounded-full bg-amber-50 text-amber-700 border border-amber-200/80 font-mono">
              {sc.actions.length}
            </span>
          )}
        </div>
        {hasActions && open && (
          <div className="space-y-0.5">
            {sc.actions.map((act) => (
              <div
                key={act}
                onClick={() => onOpenScript(sc.name)}
                style={{ paddingLeft: `${depth * 14 + 34}px` }}
                className="flex items-center gap-1.5 pr-2 py-0.5 text-[11px] text-zinc-500 hover:text-zinc-800 hover:bg-zinc-50 cursor-pointer font-mono"
              >
                <Sparkles className="w-3 h-3 text-amber-500 shrink-0" />
                <span className="truncate">{act}</span>
              </div>
            ))}
          </div>
        )}
      </div>
    );
  };


  const renderScriptFolder = (node: ScriptFolderNode, depth: number) => {
    return (
      <React.Fragment key={`sf:${node.path}`}>
        {node.folders.map((sub) => {
          const fk = `sfolder:${sub.path}`;
          const open = isExpanded(fk, true);
          return (
            <div key={fk}>
              <div
                onClick={() => toggle(fk, true)}
                onContextMenu={(e) => openMenu(e, { type: "script_folder", path: sub.path })}
                style={{ paddingLeft: `${depth * 14 + 8}px` }}
                className="group flex items-center gap-1.5 pr-2 py-1 text-[12px] text-zinc-600 hover:bg-zinc-100 rounded-sm cursor-pointer select-none"
              >
                {open ? (
                  <ChevronDown className="w-3.5 h-3.5 text-zinc-400 shrink-0" />
                ) : (
                  <ChevronRight className="w-3.5 h-3.5 text-zinc-400 shrink-0" />
                )}
                {open ? (
                  <FolderOpen className="w-3.5 h-3.5 text-amber-500 shrink-0" />
                ) : (
                  <Folder className="w-3.5 h-3.5 text-amber-500 shrink-0" />
                )}
                <span className="truncate flex-1">{sub.name}</span>
              </div>
              {open && renderScriptFolder(sub, depth + 1)}
            </div>
          );
        })}
        {node.scripts.map((sc) => renderScriptItem(sc, depth))}
      </React.Fragment>
    );
  };

  const flowsOpen = isExpanded("root:flows", true);
  const sessionsOpen = isExpanded("root:sessions", true);
  const scriptsOpen = isExpanded("root:scripts", true);
  const envsOpen = isExpanded("root:envs", true);
  const harnessSessions: HarnessSessionSummary[] = tree?.harness_sessions || [];
  const { sessionFlowGroups, rootSessionsCount, childrenByParent } = useMemo(() => {
    const flowNameMap = new Map<string, string>();
    for (const f of tree?.flows || []) flowNameMap.set(f.id, f.id);
    const idSet = new Set(harnessSessions.map((s) => s.session_id || s.id));
    const childMap = new Map<string, HarnessSessionSummary[]>();
    const roots: HarnessSessionSummary[] = [];
    for (const s of harnessSessions) {
      const pid = String(s.parent_session_id || "").trim();
      const sid = s.session_id || s.id;
      if (pid && pid !== sid && idSet.has(pid)) {
        const list = childMap.get(pid) || [];
        list.push(s);
        childMap.set(pid, list);
      } else {
        roots.push(s);
      }
    }
    const map = new Map<string, { flowId: string; flowName: string; sessions: HarnessSessionSummary[] }>();
    for (const s of roots) {
      const fid = String(s.flow_id || "").trim();
      const key = fid || "__unlinked__";
      let grp = map.get(key);
      if (!grp) {
        grp = { flowId: fid, flowName: fid ? flowNameMap.get(fid) || fid : "未关联流程", sessions: [] };
        map.set(key, grp);
      }
      grp.sessions.push(s);
    }
    const groups = Array.from(map.values()).sort((a, b) => {
      if (!a.flowId && b.flowId) return 1;
      if (a.flowId && !b.flowId) return -1;
      return a.flowId.localeCompare(b.flowId);
    });
    return { sessionFlowGroups: groups, rootSessionsCount: roots.length, childrenByParent: childMap };
  }, [harnessSessions, tree?.flows]);

  return (
    <aside
      style={{ width: `${width}px` }}
      className="shrink-0 bg-zinc-50/80 flex flex-col h-full select-none relative"
    >
      {/* Header + Project selector */}
      <div className="px-3 pt-2.5 pb-2 border-b border-zinc-200/80 space-y-2">
        <div className="flex items-center justify-between">
          <span className="text-[11px] font-semibold uppercase tracking-wider text-zinc-500">
            资源管理器
          </span>
          <div className="flex items-center gap-0.5">
            <button
              type="button"
              onClick={() => onCreateFlow("")}
              title="新建流程 (.yaml)"
              className="p-1 rounded hover:bg-zinc-200/80 text-zinc-500 hover:text-zinc-800"
            >
              <FilePlus2 className="w-3.5 h-3.5" />
            </button>
            <button
              type="button"
              onClick={() => onCreateFolder("")}
              title="新建流程文件夹"
              className="p-1 rounded hover:bg-zinc-200/80 text-zinc-500 hover:text-zinc-800"
            >
              <FolderPlus className="w-3.5 h-3.5" />
            </button>
            <button
              type="button"
              onClick={() => onCreateScript("")}
              title="新建文件（脚本 / 文本 / 自定义后缀）"
              className="p-1 rounded hover:bg-zinc-200/80 text-zinc-500 hover:text-zinc-800"
            >
              <FileCode2 className="w-3.5 h-3.5" />
            </button>
            {onImportBundle && (
              <label
                title="导入 Flow 分享包 (.zip)"
                className="p-1 rounded hover:bg-zinc-200/80 text-zinc-500 hover:text-zinc-800 cursor-pointer"
              >
                <Upload className="w-3.5 h-3.5" />
                <input
                  type="file"
                  accept=".zip"
                  className="hidden"
                  onChange={(e) => {
                    const f = e.target.files?.[0];
                    if (f) onImportBundle(f);
                    e.currentTarget.value = "";
                  }}
                />
              </label>
            )}
            <button
              type="button"
              onClick={onRefresh}
              title="刷新目录树"
              className="p-1 rounded hover:bg-zinc-200/80 text-zinc-500 hover:text-zinc-800"
            >
              <RefreshCw className="w-3.5 h-3.5" />
            </button>
          </div>
        </div>

        <Select
          value={projectId}
          onChange={onSelectProject}
          options={projects.map((p) => ({ value: p.id, label: p.name || p.id }))}
          ariaLabel="选择项目"
          className="w-full text-xs font-medium text-zinc-800 bg-white border border-zinc-200 rounded-lg px-2.5 py-1.5 transition-colors hover:border-zinc-300 focus:outline-none focus:ring-2 focus:ring-indigo-500/20 focus:border-indigo-400"
        />
      </div>

      {/* Tree Content */}
      <div className="flex-1 overflow-y-auto px-1.5 py-2 space-y-1">
        {/* flows/ */}
        <div>
          <div
            onClick={() => toggle("root:flows", true)}
            onContextMenu={(e) => openMenu(e, { type: "flows_root" })}
            className="flex items-center gap-1.5 px-1.5 py-1 text-[11px] font-semibold text-zinc-600 hover:bg-zinc-200/60 rounded cursor-pointer"
          >
            {flowsOpen ? (
              <ChevronDown className="w-3.5 h-3.5 text-zinc-400" />
            ) : (
              <ChevronRight className="w-3.5 h-3.5 text-zinc-400" />
            )}
            <Layers className="w-3.5 h-3.5 text-indigo-500" />
            <span className="flex-1">flows</span>
            <span className="text-[10px] font-normal text-zinc-400">
              {tree?.flows.length || 0}
            </span>
          </div>
          {flowsOpen && (
            <div className="mt-0.5 space-y-0.5">
              {renderFlowFolder(flowRoot, 1)}
              {(tree?.flows.length || 0) === 0 && (tree?.flow_folders.length || 0) === 0 && (
                <div className="pl-7 py-1 text-[11px] text-zinc-400">暂无流程</div>
              )}
            </div>
          )}
        </div>

        {/* scripts/ */}
        <div>
          <div
            onClick={() => toggle("root:scripts", true)}
            onContextMenu={(e) => openMenu(e, { type: "scripts_root" })}
            className="flex items-center gap-1.5 px-1.5 py-1 text-[11px] font-semibold text-zinc-600 hover:bg-zinc-200/60 rounded cursor-pointer"
          >
            {scriptsOpen ? (
              <ChevronDown className="w-3.5 h-3.5 text-zinc-400" />
            ) : (
              <ChevronRight className="w-3.5 h-3.5 text-zinc-400" />
            )}
            <FileCode2 className="w-3.5 h-3.5 text-amber-600" />
            <span className="flex-1">scripts</span>
            <span className="text-[10px] font-normal text-zinc-400">
              {tree?.scripts.length || 0}
            </span>
          </div>
          {scriptsOpen && (
            <div className="mt-0.5 space-y-0.5">
              {renderScriptFolder(scriptRoot, 1)}
              {(tree?.scripts.length || 0) === 0 && (tree?.script_folders?.length || 0) === 0 && (
                <div className="pl-7 py-1 text-[11px] text-zinc-400">暂无脚本</div>
              )}
            </div>
          )}
        </div>

        {/* environments/ */}
        <div>
          <div
            onClick={() => toggle("root:envs", true)}
            onContextMenu={(e) => openMenu(e, { type: "envs_root" })}
            className="group flex items-center gap-1.5 px-1.5 py-1 text-[11px] font-semibold text-zinc-600 hover:bg-zinc-200/60 rounded cursor-pointer"
          >
            {envsOpen ? (
              <ChevronDown className="w-3.5 h-3.5 text-zinc-400" />
            ) : (
              <ChevronRight className="w-3.5 h-3.5 text-zinc-400" />
            )}
            <Settings2 className="w-3.5 h-3.5 text-emerald-600" />
            <span className="flex-1">environments</span>
            <button
              type="button"
              title="新建环境 (.yaml)"
              onClick={(e) => {
                e.stopPropagation();
                onCreateEnv();
              }}
              className="opacity-0 group-hover:opacity-100 p-0.5 rounded hover:bg-zinc-200 text-zinc-500"
            >
              <Plus className="w-3 h-3" />
            </button>
            <span className="text-[10px] font-normal text-zinc-400">
              {tree?.environments.length || 0}
            </span>
          </div>
          {envsOpen && (
            <div className="mt-0.5 space-y-0.5">
              {(tree?.environments || []).map((env) => {
                const tabKey = `env:${env.name}`;
                const isActive = activeTabKey === tabKey;
                const isRun = activeRunEnv === env.name;
                return (
                  <div
                    key={env.name}
                    onClick={() => onOpenEnv(env.name)}
                    onContextMenu={(e) => openMenu(e, { type: "env", name: env.name })}
                    title={`environments/${env.name}.yaml`}
                    style={{ paddingLeft: "26px" }}
                    className={`flex items-center gap-1.5 pr-2 py-1 text-[12px] cursor-pointer rounded-sm transition-colors ${
                      isActive
                        ? "bg-zinc-200/75 text-zinc-900 font-medium"
                        : "text-zinc-600 hover:bg-zinc-100"
                    }`}
                  >
                    <span
                      className={`w-1.5 h-1.5 rounded-full shrink-0 ${
                        isRun ? "bg-emerald-500" : "bg-zinc-300"
                      }`}
                    />
                    <span className="truncate flex-1">
                      {env.name}
                      <span className="text-zinc-400 font-normal">.yaml</span>
                    </span>
                    {isRun && (
                      <span className="text-[9px] px-1 py-0 rounded bg-emerald-50 text-emerald-700 font-medium">
                        运行
                      </span>
                    )}
                  </div>
                );
              })}
              {(tree?.environments.length || 0) === 0 && (
                <div className="pl-7 py-1 text-[11px] text-zinc-400">暂无环境</div>
              )}
            </div>
          )}
        </div>
        {/* Harness 会话记录（仅在启用 harness 插件时显示） */}
        {harnessEnabled && (
          <div>
            <div
              onClick={() => toggle("root:sessions", true)}
              className="flex items-center gap-1.5 px-1.5 py-1 text-[11px] font-semibold text-zinc-600 hover:bg-zinc-200/60 rounded cursor-pointer"
            >
              {sessionsOpen ? (
                <ChevronDown className="w-3.5 h-3.5 text-zinc-400" />
              ) : (
                <ChevronRight className="w-3.5 h-3.5 text-zinc-400" />
              )}
              <MessageSquare className="w-3.5 h-3.5 text-violet-500" />
              <span className="flex-1">会话记录</span>
              <span className="text-[10px] font-normal text-zinc-400">
                {rootSessionsCount}
              </span>
            </div>
            {sessionsOpen && (
              <div className="mt-0.5 space-y-0.5">
                {sessionFlowGroups.map((grp) => {
                  const gk = `session-flow:${grp.flowId || "unlinked"}`;
                  const gopen = isExpanded(gk, true);
                  return (
                    <div key={gk}>
                      <div
                        onClick={() => toggle(gk, true)}
                        onContextMenu={(e) => {
                          if (grp.flowId) {
                            openMenu(e, { type: "session_flow", flowId: grp.flowId, flowName: grp.flowName });
                          }
                        }}
                        title={grp.flowId ? `${grp.flowName} (${grp.flowId}.yaml) · 右键更多操作` : "未关联流程的会话"}
                        style={{ paddingLeft: "22px" }}
                        className="group flex items-center gap-1.5 pr-2 py-1 text-[12px] text-zinc-700 hover:bg-zinc-100 cursor-pointer select-none rounded-sm"
                      >
                        {gopen ? (
                          <ChevronDown className="w-3.5 h-3.5 text-zinc-400 shrink-0" />
                        ) : (
                          <ChevronRight className="w-3.5 h-3.5 text-zinc-400 shrink-0" />
                        )}
                        <GitBranch className={`w-3.5 h-3.5 shrink-0 ${grp.flowId ? "text-indigo-500" : "text-zinc-400"}`} />
                        <span className="truncate flex-1 font-mono text-[11.5px]">
                          {grp.flowId || grp.flowName}
                        </span>
                        {grp.flowId && (
                          <button
                            type="button"
                            title={`打开流程 ${grp.flowId}`}
                            onClick={(e) => {
                              e.stopPropagation();
                              onOpenFlow(grp.flowId);
                            }}
                            className="opacity-0 group-hover:opacity-100 p-0.5 rounded hover:bg-indigo-100 text-indigo-500 hover:text-indigo-700 shrink-0"
                          >
                            <ArrowUpRight className="w-3 h-3" />
                          </button>
                        )}
                        <span className="text-[10px] font-normal text-zinc-400 shrink-0">
                          {grp.sessions.length}
                        </span>
                      </div>
                      {gopen && (
                        <div className="space-y-0.5">
                          {grp.sessions.map((s) => {
                            const sid = s.session_id || s.id;
                            const tabKey = `session:${sid}`;
                            const isActive = activeTabKey === tabKey || activeSessionId === sid;
                            const children = childrenByParent.get(sid) || [];
                            const childKey = `session-children:${sid}`;
                            const childrenOpen = isExpanded(childKey, true);
                            return (
                              <div key={sid} className="space-y-0.5">
                                <div
                                  onClick={() => onOpenSession?.(s)}
                                  onContextMenu={(e) => openMenu(e, { type: "session", session: s })}
                                  title={`${s.title || sid}\n${s.messages_count} 条消息${children.length > 0 ? ` · ${children.length} 个子会话` : ""}${s.updated_at ? ` · ${s.updated_at}` : ""}\n点击打开关联 Flow 并加载该会话记录`}
                                  style={{ paddingLeft: children.length > 0 ? "24px" : "36px" }}
                                  className={`group flex items-center gap-1.5 pr-2 py-1 text-[12px] cursor-pointer select-none rounded-sm transition-colors ${
                                    isActive
                                      ? "bg-zinc-200/75 text-zinc-900 font-medium"
                                      : "text-zinc-700 hover:bg-zinc-100"
                                  }`}
                                >
                                  {children.length > 0 && (
                                    <button
                                      type="button"
                                      onClick={(e) => {
                                        e.stopPropagation();
                                        toggle(childKey, true);
                                      }}
                                      title={childrenOpen ? "收起子会话" : "展开子会话"}
                                      className="p-0.5 -ml-1 rounded hover:bg-zinc-200/70 text-zinc-400 shrink-0"
                                    >
                                      {childrenOpen ? (
                                        <ChevronDown className="w-3 h-3" />
                                      ) : (
                                        <ChevronRight className="w-3 h-3" />
                                      )}
                                    </button>
                                  )}
                                  <MessageSquare
                                    className={`w-3.5 h-3.5 shrink-0 ${isActive ? "text-zinc-900" : "text-violet-500"}`}
                                  />
                                  <div className="min-w-0 flex-1">
                                    <div className="truncate font-mono text-[11.5px]">{sid}</div>
                                    {s.title && s.title !== sid && (
                                      <div className="truncate text-[10px] text-zinc-400">{s.title}</div>
                                    )}
                                  </div>
                                  <span className="px-1.5 py-0 text-[10px] rounded-full bg-violet-50 text-violet-700 border border-violet-200/80 font-mono shrink-0">
                                    {s.messages_count}
                                  </span>
                                </div>
                                {children.length > 0 && childrenOpen && (
                                  <div className="space-y-0.5">
                                    {children.map((ch) => {
                                      const cid = ch.session_id || ch.id;
                                      const cTabKey = `session:${cid}`;
                                      const cActive = activeTabKey === cTabKey || activeSessionId === cid;
                                      const cLabel = ch.role_label || cid;
                                      const cSub = ch.flow_id ? ch.flow_id.split("/").pop() || ch.flow_id : cid;
                                      return (
                                        <div
                                          key={cid}
                                          onClick={() => onOpenSession?.(ch)}
                                          onContextMenu={(e) => openMenu(e, { type: "session", session: ch })}
                                          title={`子会话: ${cid}\n关联子流程: ${ch.flow_id || "未关联"}\n${ch.turns} 轮 · ${ch.messages_count} 条消息${ch.updated_at ? ` · ${ch.updated_at}` : ""}\n点击打开子流程并加载对话`}
                                          style={{ paddingLeft: "48px" }}
                                          className={`group flex items-center gap-1.5 pr-2 py-1 text-[11.5px] cursor-pointer select-none rounded-sm transition-colors ${
                                            cActive
                                              ? "bg-zinc-200/75 text-zinc-900 font-medium"
                                              : "text-zinc-600 hover:bg-zinc-100"
                                          }`}
                                        >
                                          <CornerDownRight
                                            className={`w-3 h-3 shrink-0 ${cActive ? "text-violet-700" : "text-zinc-400"}`}
                                          />
                                          <div className="min-w-0 flex-1">
                                            <div className="truncate">{cLabel}</div>
                                            <div className="truncate text-[9.5px] font-mono text-zinc-400">{cSub}</div>
                                          </div>
                                          <span className="px-1.5 py-0 text-[10px] rounded-full bg-zinc-100 text-zinc-600 border border-zinc-200/80 font-mono shrink-0">
                                            {ch.messages_count}
                                          </span>
                                        </div>
                                      );
                                    })}
                                  </div>
                                )}
                              </div>
                            );
                          })}
                        </div>
                      )}
                    </div>
                  );
                })}
                {harnessSessions.length === 0 && (
                  <div className="pl-7 py-1 text-[11px] text-zinc-400">暂无会话记录</div>
                )}
              </div>
            )}
          </div>
        )}

      </div>

      {/* Subtle hint */}
      <div className="px-3 py-2 border-t border-zinc-200/80 text-[10px] text-zinc-400">
        右键文件/目录查看更多操作 · 拖拽流程可调用
      </div>

      {/* Right-Click Context Menu */}
      {menu && (
        <div
          style={{ left: menu.x, top: menu.y }}
          onClick={(e) => e.stopPropagation()}
          className="fixed z-50 w-48 py-1 rounded-lg bg-white border border-zinc-200 shadow-xl text-xs text-zinc-700"
        >
          {menu.target.type === "flows_root" && (
            <>
              <button
                type="button"
                onClick={() => {
                  setMenu(null);
                  onCreateFlow("");
                }}
                className="w-full px-3 py-1.5 text-left hover:bg-zinc-100 flex items-center gap-2"
              >
                <FilePlus2 className="w-3.5 h-3.5 text-zinc-500" />
                新建流程
              </button>
              <button
                type="button"
                onClick={() => {
                  setMenu(null);
                  onCreateFolder("");
                }}
                className="w-full px-3 py-1.5 text-left hover:bg-zinc-100 flex items-center gap-2"
              >
                <FolderPlus className="w-3.5 h-3.5 text-zinc-500" />
                新建文件夹
              </button>
            </>
          )}

          {menu.target.type === "flow_folder" && (
            <>
              <button
                type="button"
                onClick={() => {
                  const p = (menu.target as { type: "flow_folder"; path: string }).path;
                  setMenu(null);
                  onCreateFlow(p);
                }}
                className="w-full px-3 py-1.5 text-left hover:bg-zinc-100 flex items-center gap-2"
              >
                <FilePlus2 className="w-3.5 h-3.5 text-zinc-500" />
                在此新建流程
              </button>
              <button
                type="button"
                onClick={() => {
                  const p = (menu.target as { type: "flow_folder"; path: string }).path;
                  setMenu(null);
                  onCreateFolder(p);
                }}
                className="w-full px-3 py-1.5 text-left hover:bg-zinc-100 flex items-center gap-2"
              >
                <FolderPlus className="w-3.5 h-3.5 text-zinc-500" />
                新建子文件夹
              </button>
              <button
                type="button"
                onClick={() =>
                  copyText(`flows/${(menu.target as { type: "flow_folder"; path: string }).path}`)
                }
                className="w-full px-3 py-1.5 text-left hover:bg-zinc-100 flex items-center gap-2"
              >
                <Copy className="w-3.5 h-3.5 text-zinc-500" />
                复制目录路径
              </button>
              <div className="my-1 border-t border-zinc-100" />
              <button
                type="button"
                onClick={() => {
                  const p = (menu.target as { type: "flow_folder"; path: string }).path;
                  setMenu(null);
                  onDeleteFolder("flow_folder", p);
                }}
                className="w-full px-3 py-1.5 text-left hover:bg-rose-50 text-rose-600 flex items-center gap-2"
              >
                <Trash2 className="w-3.5 h-3.5" />
                删除文件夹
              </button>
            </>
          )}

          {menu.target.type === "flow" && (() => {
            const fl = menu.target.flow;
            const canCall = Boolean(activeFlowId && activeFlowId !== fl.id && onInsertSubflow);
            return (
              <>
                <button
                  type="button"
                  onClick={() => {
                    setMenu(null);
                    onOpenFlow(fl.id);
                  }}
                  className="w-full px-3 py-1.5 text-left hover:bg-zinc-100 flex items-center gap-2"
                >
                  <GitBranch className="w-3.5 h-3.5 text-blue-500" />
                  打开流程
                </button>
                {onNewFlowSession && (
                  <button
                    type="button"
                    onClick={() => {
                      setMenu(null);
                      onNewFlowSession(fl.id);
                    }}
                    className="w-full px-3 py-1.5 text-left hover:bg-violet-50 text-violet-700 flex items-center gap-2"
                  >
                    <MessageSquare className="w-3.5 h-3.5" />
                    新开会话
                  </button>
                )}
                {canCall && (
                  <button
                    type="button"
                    onClick={() => {
                      setMenu(null);
                      onInsertSubflow?.(fl);
                    }}
                    className="w-full px-3 py-1.5 text-left hover:bg-indigo-50 text-indigo-700 flex items-center gap-2"
                  >
                    <Plus className="w-3.5 h-3.5" />
                    作为子流程插入画布
                  </button>
                )}
                <button
                  type="button"
                  onClick={() => {
                    setMenu(null);
                    onRenameItem("flow", fl.id);
                  }}
                  className="w-full px-3 py-1.5 text-left hover:bg-zinc-100 flex items-center gap-2"
                >
                  <Pencil className="w-3.5 h-3.5 text-zinc-500" />
                  重命名
                </button>
                <button
                  type="button"
                  onClick={() => copyText(fl.id)}
                  className="w-full px-3 py-1.5 text-left hover:bg-zinc-100 flex items-center gap-2"
                >
                  <Copy className="w-3.5 h-3.5 text-zinc-500" />
                  复制流程 ID
                </button>
                {onExportBundle && (
                  <button
                    type="button"
                    onClick={() => {
                      setMenu(null);
                      onExportBundle(fl.id);
                    }}
                    className="w-full px-3 py-1.5 text-left hover:bg-emerald-50 text-emerald-700 flex items-center gap-2"
                  >
                    <Download className="w-3.5 h-3.5" />
                    导出为分享包 (.zip)
                  </button>
                )}
                <div className="my-1 border-t border-zinc-100" />
                <button
                  type="button"
                  onClick={() => {
                    setMenu(null);
                    onDeleteItem("flow", fl.id);
                  }}
                  className="w-full px-3 py-1.5 text-left hover:bg-rose-50 text-rose-600 flex items-center gap-2"
                >
                  <Trash2 className="w-3.5 h-3.5" />
                  删除流程
                </button>
              </>
            );
          })()}

          {menu.target.type === "session_flow" && (() => {
            const sf = menu.target;
            return (
              <>
                <button
                  type="button"
                  onClick={() => {
                    setMenu(null);
                    onOpenFlow(sf.flowId);
                  }}
                  className="w-full px-3 py-1.5 text-left hover:bg-zinc-100 flex items-center gap-2"
                >
                  <GitBranch className="w-3.5 h-3.5 text-blue-500" />
                  打开流程
                </button>
                {onNewFlowSession && (
                  <button
                    type="button"
                    onClick={() => {
                      setMenu(null);
                      onNewFlowSession(sf.flowId);
                    }}
                    className="w-full px-3 py-1.5 text-left hover:bg-violet-50 text-violet-700 flex items-center gap-2"
                  >
                    <MessageSquare className="w-3.5 h-3.5" />
                    新开会话
                  </button>
                )}
                <button
                  type="button"
                  onClick={() => copyText(sf.flowId)}
                  className="w-full px-3 py-1.5 text-left hover:bg-zinc-100 flex items-center gap-2"
                >
                  <Copy className="w-3.5 h-3.5 text-zinc-500" />
                  复制流程 ID
                </button>
              </>
            );
          })()}

          {menu.target.type === "session" && (() => {
            const sess = menu.target.session;
            const sid = sess.session_id || sess.id;
            return (
              <>
                <button
                  type="button"
                  onClick={() => {
                    setMenu(null);
                    onOpenSession?.(sess);
                  }}
                  className="w-full px-3 py-1.5 text-left hover:bg-zinc-100 flex items-center gap-2"
                >
                  <MessageSquare className="w-3.5 h-3.5 text-violet-500" />
                  打开会话（关联 Flow）
                </button>
                {sess.flow_id && (
                  <button
                    type="button"
                    onClick={() => {
                      setMenu(null);
                      onOpenFlow(sess.flow_id!);
                    }}
                    className="w-full px-3 py-1.5 text-left hover:bg-zinc-100 flex items-center gap-2"
                  >
                    <GitBranch className="w-3.5 h-3.5 text-blue-500" />
                    仅打开关联 Flow
                  </button>
                )}
                <button
                  type="button"
                  onClick={() => {
                    setMenu(null);
                    onRenameItem("session", sid);
                  }}
                  className="w-full px-3 py-1.5 text-left hover:bg-zinc-100 flex items-center gap-2"
                >
                  <Pencil className="w-3.5 h-3.5 text-zinc-500" />
                  重命名会话
                </button>
                <button
                  type="button"
                  onClick={() => copyText(sid)}
                  className="w-full px-3 py-1.5 text-left hover:bg-zinc-100 flex items-center gap-2"
                >
                  <Copy className="w-3.5 h-3.5 text-zinc-500" />
                  复制会话 ID
                </button>
                <div className="my-1 border-t border-zinc-100" />
                <button
                  type="button"
                  onClick={() => {
                    setMenu(null);
                    onDeleteItem("session", sid);
                  }}
                  className="w-full px-3 py-1.5 text-left hover:bg-rose-50 text-rose-600 flex items-center gap-2"
                >
                  <Trash2 className="w-3.5 h-3.5" />
                  删除会话
                </button>
              </>
            );
          })()}

          {menu.target.type === "scripts_root" && (
            <>
              <button
                type="button"
                onClick={() => {
                  setMenu(null);
                  onCreateScript("");
                }}
                className="w-full px-3 py-1.5 text-left hover:bg-zinc-100 flex items-center gap-2"
              >
                <FilePlus2 className="w-3.5 h-3.5 text-amber-600" />
                新建文件
              </button>
              <button
                type="button"
                onClick={() => {
                  setMenu(null);
                  onCreateScriptFolder("");
                }}
                className="w-full px-3 py-1.5 text-left hover:bg-zinc-100 flex items-center gap-2"
              >
                <FolderPlus className="w-3.5 h-3.5 text-zinc-500" />
                新建文件夹
              </button>
            </>
          )}

          {menu.target.type === "script_folder" && (
            <>
              <button
                type="button"
                onClick={() => {
                  const p = (menu.target as { type: "script_folder"; path: string }).path;
                  setMenu(null);
                  onCreateScript(p);
                }}
                className="w-full px-3 py-1.5 text-left hover:bg-zinc-100 flex items-center gap-2"
              >
                <FilePlus2 className="w-3.5 h-3.5 text-amber-600" />
                在此新建文件
              </button>
              <button
                type="button"
                onClick={() => {
                  const p = (menu.target as { type: "script_folder"; path: string }).path;
                  setMenu(null);
                  onCreateScriptFolder(p);
                }}
                className="w-full px-3 py-1.5 text-left hover:bg-zinc-100 flex items-center gap-2"
              >
                <FolderPlus className="w-3.5 h-3.5 text-zinc-500" />
                新建子文件夹
              </button>
              <button
                type="button"
                onClick={() =>
                  copyText(`scripts/${(menu.target as { type: "script_folder"; path: string }).path}`)
                }
                className="w-full px-3 py-1.5 text-left hover:bg-zinc-100 flex items-center gap-2"
              >
                <Copy className="w-3.5 h-3.5 text-zinc-500" />
                复制目录路径
              </button>
              <div className="my-1 border-t border-zinc-100" />
              <button
                type="button"
                onClick={() => {
                  const p = (menu.target as { type: "script_folder"; path: string }).path;
                  setMenu(null);
                  onDeleteFolder("script_folder", p);
                }}
                className="w-full px-3 py-1.5 text-left hover:bg-rose-50 text-rose-600 flex items-center gap-2"
              >
                <Trash2 className="w-3.5 h-3.5" />
                删除文件夹
              </button>
            </>
          )}

          {menu.target.type === "script" && (() => {
            const sc = menu.target.script;
            return (
              <>
                <button
                  type="button"
                  onClick={() => {
                    setMenu(null);
                    onOpenScript(sc.name);
                  }}
                  className="w-full px-3 py-1.5 text-left hover:bg-zinc-100 flex items-center gap-2"
                >
                  <FileCode2 className="w-3.5 h-3.5 text-amber-600" />
                  打开文件
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setMenu(null);
                    onRenameItem("script", sc.name);
                  }}
                  className="w-full px-3 py-1.5 text-left hover:bg-zinc-100 flex items-center gap-2"
                >
                  <Pencil className="w-3.5 h-3.5 text-zinc-500" />
                  重命名
                </button>
                <button
                  type="button"
                  onClick={() => copyText(`scripts/${sc.filename}`)}
                  className="w-full px-3 py-1.5 text-left hover:bg-zinc-100 flex items-center gap-2"
                >
                  <Copy className="w-3.5 h-3.5 text-zinc-500" />
                  复制路径
                </button>
                <div className="my-1 border-t border-zinc-100" />
                <button
                  type="button"
                  onClick={() => {
                    setMenu(null);
                    onDeleteItem("script", sc.name);
                  }}
                  className="w-full px-3 py-1.5 text-left hover:bg-rose-50 text-rose-600 flex items-center gap-2"
                >
                  <Trash2 className="w-3.5 h-3.5" />
                  删除文件
                </button>
              </>
            );
          })()}

          {menu.target.type === "envs_root" && (
            <button
              type="button"
              onClick={() => {
                setMenu(null);
                onCreateEnv();
              }}
              className="w-full px-3 py-1.5 text-left hover:bg-zinc-100 flex items-center gap-2"
            >
              <Settings2 className="w-3.5 h-3.5 text-emerald-600" />
              新建环境 (.yaml)
            </button>
          )}

          {menu.target.type === "env" && (() => {
            const ename = menu.target.name;
            return (
              <>
                <button
                  type="button"
                  onClick={() => {
                    setMenu(null);
                    onOpenEnv(ename);
                  }}
                  className="w-full px-3 py-1.5 text-left hover:bg-zinc-100 flex items-center gap-2"
                >
                  <Settings2 className="w-3.5 h-3.5 text-emerald-600" />
                  打开环境配置
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setMenu(null);
                    onRenameItem("env", ename);
                  }}
                  className="w-full px-3 py-1.5 text-left hover:bg-zinc-100 flex items-center gap-2"
                >
                  <Pencil className="w-3.5 h-3.5 text-zinc-500" />
                  重命名
                </button>
                <button
                  type="button"
                  onClick={() => copyText(`environments/${ename}.yaml`)}
                  className="w-full px-3 py-1.5 text-left hover:bg-zinc-100 flex items-center gap-2"
                >
                  <Copy className="w-3.5 h-3.5 text-zinc-500" />
                  复制路径
                </button>
                <div className="my-1 border-t border-zinc-100" />
                <button
                  type="button"
                  onClick={() => {
                    setMenu(null);
                    onDeleteItem("env", ename);
                  }}
                  className="w-full px-3 py-1.5 text-left hover:bg-rose-50 text-rose-600 flex items-center gap-2"
                >
                  <Trash2 className="w-3.5 h-3.5" />
                  删除环境
                </button>
              </>
            );
          })()}
        </div>
      )}
    </aside>
  );
};
