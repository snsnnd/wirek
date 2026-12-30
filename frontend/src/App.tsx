import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Bot,
  Database,
  FileCode2,
  Files,
  GitBranch,
  History,
  Puzzle,
  Settings,
  Settings2,
  X,
} from "lucide-react";
import {
  api,
  FlowListItem,
  HarnessSessionSummary,
  LiveRunOutput,
  PluginPack,
  ProjectSummary,
  ProjectTree,
  StepMeta,
} from "./api";
import { EnvEditorPane } from "./components/EnvEditorPane";
import { ExplorerSidebar } from "./components/ExplorerSidebar";
import { FlowCanvasPane } from "./components/FlowCanvasPane";
import { HarnessSessionPane } from "./components/HarnessSessionPane";
import { InterfacesView } from "./components/InterfacesView";
import { OutputPanel } from "./components/OutputPanel";
import { ResizeHandle } from "./components/ResizeHandle";
import { PluginsView } from "./components/PluginsView";
import { RunsView } from "./components/RunsView";
import { ScriptEditorPane } from "./components/ScriptEditorPane";
import { SettingsView } from "./components/SettingsView";
import { loadShortcuts, matchesShortcut, saveShortcuts, ShortcutConfig } from "./shortcuts";

type Activity = "explorer" | "plugins" | "interfaces" | "runs" | "settings";

interface EditorTab {
  key: string; // "flow:<id>" | "script:<name>"
  kind: "flow" | "script" | "env" | "session";
  id: string;
  label: string;
}

interface CreateModalState {
  kind: "flow" | "script" | "folder" | "script_folder" | "env";
  prefix?: string;
}


const WORKSPACE_STATE_KEY = "wirek_workspace_state_v1";
const VALID_ACTIVITIES: Activity[] = ["explorer", "plugins", "interfaces", "runs", "settings"];

interface SavedProjectState {
  tabs?: EditorTab[];
  activeTabKey?: string;
  activeEnv?: string;
}

interface SavedWorkspaceState {
  projectId?: string;
  activity?: Activity;
  explorerOpen?: boolean;
  explorerWidth?: number;
  outputOpen?: boolean;
  outputHeight?: number;
  byProject?: Record<string, SavedProjectState>;
}

function loadSavedWorkspace(): SavedWorkspaceState {
  try {
    const raw = localStorage.getItem(WORKSPACE_STATE_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === "object" ? parsed : {};
  } catch {
    return {};
  }
}

function saveWorkspaceState(state: SavedWorkspaceState): void {
  try {
    localStorage.setItem(WORKSPACE_STATE_KEY, JSON.stringify(state));
  } catch {
    // ignore storage quota errors
  }
}

const ANY_FILE_EXT_RE = /\.[0-9A-Za-z][0-9A-Za-z0-9_-]{0,15}$/;

function scriptRelPath(scriptId: string): string {
  return ANY_FILE_EXT_RE.test(scriptId) ? scriptId : `${scriptId}.py`;
}

function scriptTabLabel(scriptId: string): string {
  const base = scriptId.includes("/") ? scriptId.slice(scriptId.lastIndexOf("/") + 1) : scriptId;
  return ANY_FILE_EXT_RE.test(base) ? base : `${base}.py`;
}

function buildScriptTemplate(ext: string, actionSlug: string): string {
  const slug = actionSlug.replace(/[^0-9A-Za-z_]/g, "_") || "demo";
  if (ext === ".sh") {
    return `#!/usr/bin/env bash
# @action {"name": "custom.${slug}", "label": "${slug}", "description": "Shell 脚本积木", "params": {"value": {"type": "string", "default": "hello"}}}
set -euo pipefail

# 参数也可从 stdin JSON 读取，或直接使用环境变量 WIREK_PARAM_<KEY> / WIREK_PARAMS_JSON
VAL="\${WIREK_PARAM_VALUE:-hello}"
printf '{"ok": true, "actual": {"echo": "%s"}}\n' "$VAL"
`;
  }
  if (ext === ".js") {
    return `// @action {
//   "name": "custom.${slug}",
//   "label": "${slug}",
//   "description": "Node.js 脚本积木",
//   "params": {
//     "value": {"type": "string", "default": "hello"}
//   }
// }
const fs = require("fs");
const input = JSON.parse(fs.readFileSync(0, "utf8") || "{}");
const value = input?.params?.value ?? "hello";
process.stdout.write(JSON.stringify({ ok: true, actual: { echo: value } }) + "\n");
`;
  }
  if (ext === ".ps1") {
    return `# @action {"name": "custom.${slug}", "label": "${slug}", "description": "PowerShell 脚本积木", "params": {"value": {"type": "string", "default": "hello"}}}
$raw = [Console]::In.ReadToEnd()
$payload = if ($raw) { $raw | ConvertFrom-Json } else { @{ params = @{} } }
$val = if ($payload.params.value) { $payload.params.value } else { "hello" }
@{ ok = $true; actual = @{ echo = $val } } | ConvertTo-Json -Compress
`;
  }
  if (ext === ".bat" || ext === ".cmd") {
    return `@echo off
:: @action {"name": "custom.${slug}", "label": "${slug}", "description": "Windows Batch 脚本积木", "params": {"value": {"type": "string", "default": "hello"}}}
setlocal
if "%WIREK_PARAM_VALUE%"=="" set WIREK_PARAM_VALUE=hello
echo {"ok": true, "actual": {"echo": "%WIREK_PARAM_VALUE%"}}
`;
  }
  if (ext === ".py") {
    return `from wirek.sdk import action

@action("custom.${slug}", label="${slug}")
def run(ctx, value: str = "hello"):
    return {"echo": value}
`;
  }
  // 自定义后缀文件（.txt/.md/.json/.log 等）创建为空文件
  return "";
}

export function App() {
  const initialSavedRef = useRef<SavedWorkspaceState | null>(null);
  if (initialSavedRef.current === null) {
    initialSavedRef.current = loadSavedWorkspace();
  }
  const initialSaved = initialSavedRef.current;
  const hydratedRef = useRef<boolean>(false);

  const [activity, setActivity] = useState<Activity>(() =>
    initialSaved.activity && VALID_ACTIVITIES.includes(initialSaved.activity)
      ? initialSaved.activity
      : "explorer"
  );
  const [projects, setProjects] = useState<ProjectSummary[]>([]);
  const [projectId, setProjectId] = useState<string>("");
  const [tree, setTree] = useState<ProjectTree | null>(null);
  const [atoms, setAtoms] = useState<StepMeta[]>([]);
  const [packs, setPacks] = useState<PluginPack[]>([]);
  const [portLabels, setPortLabels] = useState<Record<string, string>>({});

  // Multi-tab editor state
  const [tabs, setTabs] = useState<EditorTab[]>([]);
  const [activeTabKey, setActiveTabKey] = useState<string>("");
  const [dirtyTabs, setDirtyTabs] = useState<Record<string, boolean>>({});
  const setTabDirty = useCallback((key: string, isDirty: boolean) => {
    setDirtyTabs((prev) => (prev[key] === isDirty ? prev : { ...prev, [key]: isDirty }));
  }, []);
  const canLeaveActiveTab = useCallback(
    (nextKey?: string) => {
      if (!activeTabKey || nextKey === activeTabKey) return true;
      if (!dirtyTabs[activeTabKey]) return true;
      return window.confirm("当前文件有未保存修改，切换后这些修改会丢失。是否继续？");
    },
    [activeTabKey, dirtyTabs]
  );
  const [pendingInsertSubflow, setPendingInsertSubflow] = useState<{
    flow: FlowListItem;
    seq: number;
  } | null>(null);

  // Live bottom Output panel (core mechanism, independent of reporters plugin)
  const [liveOutput, setLiveOutput] = useState<LiveRunOutput | null>(null);
  const [outputOpen, setOutputOpen] = useState<boolean>(() => Boolean(initialSaved.outputOpen));
  const [explorerOpen, setExplorerOpen] = useState<boolean>(() => initialSaved.explorerOpen !== false);
  const [shortcuts, setShortcuts] = useState<ShortcutConfig>(() => loadShortcuts());

  const handleUpdateShortcuts = useCallback((next: ShortcutConfig) => {
    setShortcuts(next);
    saveShortcuts(next);
  }, []);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      const tag = (e.target as HTMLElement | null)?.tagName;
      const isEditable =
        tag === "INPUT" ||
        tag === "TEXTAREA" ||
        tag === "SELECT" ||
        Boolean((e.target as HTMLElement | null)?.closest?.(".cm-editor"));
      if (isEditable) return;
      if (matchesShortcut(e, shortcuts.toggleExplorer)) {
        e.preventDefault();
        setActivity("explorer");
        setExplorerOpen((v) => !v);
        return;
      }
      if (matchesShortcut(e, shortcuts.toggleOutput)) {
        e.preventDefault();
        setActivity("explorer");
        setExplorerOpen(true);
        setOutputOpen((v) => !v);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [shortcuts.toggleExplorer, shortcuts.toggleOutput]);
  const [explorerWidth, setExplorerWidth] = useState<number>(() => (typeof initialSaved.explorerWidth === "number" && initialSaved.explorerWidth >= 160 ? initialSaved.explorerWidth : 248));
  const [outputHeight, setOutputHeight] = useState<number>(() => (typeof initialSaved.outputHeight === "number" && initialSaved.outputHeight >= 100 ? initialSaved.outputHeight : 212));
  const [activeEnv, setActiveEnv] = useState<string>("");
  const [harnessLoadRequest, setHarnessLoadRequest] = useState<{
    flowId: string;
    sessionId: string;
    seq: number;
  } | null>(null);
  const [harnessNewSessionRequest, setHarnessNewSessionRequest] = useState<{
    flowId: string;
    seq: number;
  } | null>(null);
  const [tabSessions, setTabSessions] = useState<Record<string, string>>({});
  const [fsTick, setFsTick] = useState<{ tick: number; changed: string[] }>({ tick: 0, changed: [] });
  const [renameModal, setRenameModal] = useState<{ kind: "flow" | "script" | "env" | "session"; oldId: string } | null>(null);
  const [renameInput, setRenameInput] = useState("");
  const [renameError, setRenameError] = useState("");
  const [bundleReport, setBundleReport] = useState<any | null>(null);

  // Create modal
  const [createModal, setCreateModal] = useState<CreateModalState | null>(null);
  const [createInput, setCreateInput] = useState("");
  const [createScriptExt, setCreateScriptExt] = useState<string>(".py");
  const [createError, setCreateError] = useState("");

  // Whether optional "reporters" plugin is enabled for the active project
  const reportersEnabled = useMemo(() => {
    return packs.some(
      (p) => Boolean(p.enabled) && ((p.listener_ids?.length ?? 0) > 0 || p.id === "reporters")
    );
  }, [packs]);

  // If reporters gets disabled while viewing Runs, jump back to Explorer
  useEffect(() => {
    if (packs.length > 0 && activity === "runs" && !reportersEnabled) {
      setActivity("explorer");
    }
  }, [activity, reportersEnabled, packs.length]);

  const harnessEnabled = useMemo(() => {
    const hp = packs.find((p) => p.id === "harness");
    return Boolean(hp?.enabled);
  }, [packs]);

  // Map action name -> defining script name (for Go-to-Definition on @action nodes)
  const scriptActionMap = useMemo(() => {
    const map: Record<string, string> = {};
    for (const sc of tree?.scripts || []) {
      for (const act of sc.actions || []) {
        map[act] = sc.name;
      }
    }
    return map;
  }, [tree]);

  const loadWorkspace = useCallback(async (pid: string, openDefaultTab = false) => {
    if (!pid) return;
    const [treeData, metaData] = await Promise.all([
      api.getProjectTree(pid),
      api.getFlowMeta(pid),
    ]);
    setTree(treeData);
    setAtoms(metaData.atoms || []);
    setPacks(metaData.packs || []);
    setPortLabels(metaData.port_labels || {});

    if (openDefaultTab) {
      const savedProj = loadSavedWorkspace().byProject?.[pid];
      const flowIds = new Set((treeData.flows || []).map((f) => f.id));
      const scriptNames = new Set((treeData.scripts || []).map((s) => s.name));
      const envNames = new Set((treeData.environments || []).map((e) => e.name));
      const sessionIds = new Set((treeData.harness_sessions || []).map((s) => s.session_id || s.id));

      const restoredEnv =
        savedProj?.activeEnv && envNames.has(savedProj.activeEnv)
          ? savedProj.activeEnv
          : savedProj?.activeEnv === ""
          ? ""
          : treeData.environments?.[0]?.name || "";
      setActiveEnv(restoredEnv);

      const validSavedTabs: EditorTab[] = Array.isArray(savedProj?.tabs)
        ? savedProj!.tabs.filter((t) => {
            if (!t || typeof t.key !== "string" || typeof t.id !== "string") return false;
            if (t.kind === "flow") return flowIds.has(t.id);
            if (t.kind === "script") return scriptNames.has(t.id);
            if (t.kind === "env") return envNames.has(t.id);
            if (t.kind === "session") return sessionIds.has(t.id);
            return false;
          })
        : [];

      if (validSavedTabs.length > 0) {
        setTabs(validSavedTabs);
        const targetKey =
          savedProj?.activeTabKey && validSavedTabs.some((t) => t.key === savedProj.activeTabKey)
            ? savedProj.activeTabKey
            : validSavedTabs[0].key;
        setActiveTabKey(targetKey);
      } else {
        const initialTabs: EditorTab[] = [];
        if (treeData.flows.length > 0) {
          const first = treeData.flows[0];
          const base = first.id.includes("/") ? first.id.slice(first.id.lastIndexOf("/") + 1) : first.id;
          initialTabs.push({
            key: `flow:${first.id}`,
            kind: "flow",
            id: first.id,
            label: `${base}.yaml`,
          });
        }
        if (treeData.scripts.length > 0) {
          const sc = treeData.scripts[0];
          initialTabs.push({
            key: `script:${sc.name}`,
            kind: "script",
            id: sc.name,
            label: sc.filename,
          });
        }
        setTabs(initialTabs);
        setActiveTabKey(initialTabs[0]?.key || "");
      }
      hydratedRef.current = true;
    }
  }, []);

  // Initial projects fetch: 首次启动无项目时自动创建默认项目，保证插件开关与工作区可用
  useEffect(() => {
    api.listProjects().then(async (rawList) => {
      let list = rawList;
      if (list.length === 0) {
        try {
          const created = await api.saveProject({
            id: "default",
            name: "默认项目",
            description: "",
            default_env: "",
          });
          list = [created];
        } catch {
          list = [];
        }
      }
      setProjects(list);
      if (list.length > 0) {
        const savedPid = initialSavedRef.current?.projectId;
        const targetId = savedPid && list.some((p) => p.id === savedPid) ? savedPid : list[0].id;
        setProjectId(targetId);
        loadWorkspace(targetId, true);
      } else {
        // 兜底：项目创建失败时也加载全局插件元数据，保证插件中心能展示动态发现的插件包
        try {
          const metaData = await api.getFlowMeta("");
          setAtoms(metaData.atoms || []);
          setPacks(metaData.packs || []);
          setPortLabels(metaData.port_labels || {});
        } catch {
          // ignore initial meta load errors
        }
      }
    });
  }, [loadWorkspace]);

  // Persist workspace view, active project, and per-project open tabs across reloads
  useEffect(() => {
    if (!hydratedRef.current || !projectId) return;
    const prev = loadSavedWorkspace();
    saveWorkspaceState({
      ...prev,
      projectId,
      activity,
      explorerOpen,
      explorerWidth,
      outputOpen,
      outputHeight,
      byProject: {
        ...(prev.byProject || {}),
        [projectId]: {
          tabs,
          activeTabKey,
          activeEnv,
        },
      },
    });
  }, [projectId, activity, explorerOpen, explorerWidth, outputOpen, outputHeight, tabs, activeTabKey, activeEnv]);

  // Live SSE sync: auto-refresh tree & open tabs when external Agent/CLI/MCP edits project files
  useEffect(() => {
    if (!projectId || typeof EventSource === "undefined") return;
    let closed = false;
    const es = new EventSource(`/api/projects/${encodeURIComponent(projectId)}/events`);
    es.onmessage = (ev) => {
      if (closed) return;
      try {
        const msg = JSON.parse(ev.data);
        if (msg?.type === "fs_changed") {
          loadWorkspace(projectId, false);
          setFsTick((prev) => ({ tick: prev.tick + 1, changed: msg.changed || [] }));
        }
      } catch {
        // ignore
      }
    };
    return () => {
      closed = true;
      es.close();
    };
  }, [projectId, loadWorkspace]);

  const handleSelectProject = (pid: string) => {
    if (Object.values(dirtyTabs).some(Boolean)) {
      if (!window.confirm("当前有未保存修改的文件，切换项目后这些修改会丢失。是否继续？")) return;
    }
    hydratedRef.current = false;
    setProjectId(pid);
    setTabs([]);
    setActiveTabKey("");
    setDirtyTabs({});
    setTabSessions({});
    setLiveOutput(null);
    loadWorkspace(pid, true);
  };

  const openFlowTab = useCallback((flowId: string, opts?: { preserveSession?: boolean }) => {
    const key = `flow:${flowId}`;
    if (!canLeaveActiveTab(key)) return;
    const base = flowId.includes("/") ? flowId.slice(flowId.lastIndexOf("/") + 1) : flowId;
    setTabs((prev) =>
      prev.some((t) => t.key === key)
        ? prev
        : [...prev, { key, kind: "flow", id: flowId, label: `${base}.yaml` }]
    );
    if (!opts?.preserveSession) {
      setTabSessions((prev) => {
        if (!(key in prev)) return prev;
        const next = { ...prev };
        delete next[key];
        return next;
      });
    }
    setActiveTabKey(key);
    setActivity("explorer");
  }, [canLeaveActiveTab]);

  const openScriptTab = useCallback((scriptName: string) => {
    const key = `script:${scriptName}`;
    if (!canLeaveActiveTab(key)) return;
    setTabs((prev) =>
      prev.some((t) => t.key === key)
        ? prev
        : [...prev, { key, kind: "script", id: scriptName, label: scriptTabLabel(scriptName) }]
    );
    setActiveTabKey(key);
    setActivity("explorer");
  }, [canLeaveActiveTab]);

  const openEnvTab = useCallback((envName: string) => {
    const key = `env:${envName}`;
    if (!canLeaveActiveTab(key)) return;
    setTabs((prev) =>
      prev.some((t) => t.key === key)
        ? prev
        : [...prev, { key, kind: "env", id: envName, label: `${envName}.yaml` }]
    );
    setActiveTabKey(key);
    setActivity("explorer");
  }, [canLeaveActiveTab]);

  const openSessionTab = useCallback((sessionId: string) => {
    const key = `session:${sessionId}`;
    if (!canLeaveActiveTab(key)) return;
    setTabs((prev) =>
      prev.some((t) => t.key === key)
        ? prev
        : [...prev, { key, kind: "session", id: sessionId, label: sessionId }]
    );
    setActiveTabKey(key);
    setActivity("explorer");
  }, [canLeaveActiveTab]);

  const openNewFlowSession = useCallback(
    (flowId: string) => {
      openFlowTab(flowId);
      setHarnessLoadRequest(null);
      setHarnessNewSessionRequest((prev) => ({
        flowId,
        seq: (prev?.seq || 0) + 1,
      }));
      setLiveOutput(null);
    },
    [openFlowTab]
  );

  const openHarnessSession = useCallback(
    (session: HarnessSessionSummary) => {
      const sid = session.session_id || session.id;
      const fid = String(session.flow_id || "").trim();
      if (fid) {
        const key = `flow:${fid}`;
        openFlowTab(fid, { preserveSession: true });
        setTabSessions((prev) => ({ ...prev, [key]: sid }));
        setHarnessLoadRequest((prev) => ({
          flowId: fid,
          sessionId: sid,
          seq: (prev?.seq || 0) + 1,
        }));
      } else {
        openSessionTab(sid);
      }
    },
    [openFlowTab, openSessionTab]
  );

  const closeTab = (key: string, force = false) => {
    if (!force && dirtyTabs[key]) {
      if (!window.confirm("当前文件有未保存的修改，确定要关闭吗？")) return;
    }
    setDirtyTabs((prev) => {
      if (!(key in prev)) return prev;
      const next = { ...prev };
      delete next[key];
      return next;
    });
    setTabSessions((prev) => {
      if (!(key in prev)) return prev;
      const next = { ...prev };
      delete next[key];
      return next;
    });
    setTabs((prev) => {
      const idx = prev.findIndex((t) => t.key === key);
      const next = prev.filter((t) => t.key !== key);
      if (activeTabKey === key) {
        const fallback = next[Math.min(idx, next.length - 1)]?.key || "";
        setActiveTabKey(fallback);
      }
      return next;
    });
  };

  const activeTab = useMemo(
    () => tabs.find((t) => t.key === activeTabKey) || null,
    [tabs, activeTabKey]
  );

  const handleTogglePack = async (packId: string, enabled: boolean) => {
    const cur = projects.find((p) => p.id === projectId);
    if (!cur) return;
    const set = new Set(cur.enabled_plugins || []);
    if (enabled) set.add(packId);
    else set.delete(packId);
    const updated = await api.saveProject({
      ...cur,
      id: projectId,
      enabled_plugins: Array.from(set),
    });
    setProjects((prev) => prev.map((p) => (p.id === projectId ? updated : p)));
    await loadWorkspace(projectId, false);
  };

  const handleDeleteItem = async (kind: "flow" | "script" | "env" | "session", id: string) => {
    if (!projectId) return;
    try {
      if (kind === "flow") await api.deleteFlow(projectId, id);
      else if (kind === "script") await api.deleteScript(projectId, id);
      else if (kind === "env") {
        await api.deleteEnv(projectId, id);
        if (activeEnv === id) setActiveEnv("");
      } else if (kind === "session") {
        const childCount = (tree?.harness_sessions || []).filter(
          (s) => String(s.parent_session_id || "").trim() === id
        ).length;
        const msg =
          childCount > 0
            ? `确定删除会话记录 ${id} 及其 ${childCount} 个子会话吗？此操作会删除本地会话文件且不可恢复。`
            : `确定删除会话记录 ${id} 吗？此操作会删除本地会话文件且不可恢复。`;
        if (!window.confirm(msg)) return;
        await api.deleteHarnessSession(projectId, id, true);
      }
      closeTab(`${kind}:${id}`, true);
      await loadWorkspace(projectId, false);
    } catch {
      // ignore
    }
  };

  const handleDeleteFolder = async (kind: "flow_folder" | "script_folder", path: string) => {
    if (!projectId) return;
    const label = kind === "flow_folder" ? `流程文件夹 flows/${path}` : `文件夹 scripts/${path}`;
    if (!window.confirm(`确定删除${label}及其中全部内容吗？此操作不可恢复。`)) return;
    try {
      if (kind === "flow_folder") await api.deleteFlowFolder(projectId, path);
      else await api.deleteScriptFolder(projectId, path);
      const tabPrefix = kind === "flow_folder" ? `flow:${path}/` : `script:${path}/`;
      setTabs((prev) => {
        const removed = prev.filter((t) => t.key.startsWith(tabPrefix));
        if (removed.length === 0) return prev;
        const next = prev.filter((t) => !t.key.startsWith(tabPrefix));
        if (removed.some((t) => t.key === activeTabKey)) {
          setActiveTabKey(next.length > 0 ? next[next.length - 1].key : "");
        }
        return next;
      });
      setDirtyTabs((prev) => {
        const next = { ...prev };
        for (const k of Object.keys(next)) {
          if (k.startsWith(tabPrefix)) delete next[k];
        }
        return next;
      });
      await loadWorkspace(projectId, false);
    } catch (err: any) {
      window.alert(err?.message || "删除文件夹失败");
    }
  };

  const handleRenameSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!renameModal || !projectId) return;
    const nextId = renameInput.trim();
    if (!nextId) {
      setRenameError("新名称不能为空");
      return;
    }
    setRenameError("");
    try {
      if (renameModal.kind === "session") {
        const res = await api.renameHarnessSession(projectId, renameModal.oldId, nextId);
        const oldKey = `session:${renameModal.oldId}`;
        const newKey = `session:${res.new_id}`;
        setTabs((prev) =>
          prev.map((t) => (t.key === oldKey ? { ...t, key: newKey, id: res.new_id, label: res.new_id } : t))
        );
        setDirtyTabs((prev) => {
          if (!(oldKey in prev)) return prev;
          const next = { ...prev, [newKey]: prev[oldKey] };
          delete next[oldKey];
          return next;
        });
        if (activeTabKey === oldKey) setActiveTabKey(newKey);
        await loadWorkspace(projectId, false);
        setRenameModal(null);
        return;
      }
      const res = await api.renameItem(projectId, renameModal.kind, renameModal.oldId, nextId);
      const oldKey = `${renameModal.kind}:${renameModal.oldId}`;
      const newKey = `${renameModal.kind}:${res.new_id}`;
      const base = res.new_id.includes("/") ? res.new_id.slice(res.new_id.lastIndexOf("/") + 1) : res.new_id;
      const nextLabel = renameModal.kind === "script" ? scriptTabLabel(res.new_id) : `${base}.yaml`;
      setTabs((prev) =>
        prev.map((t) => (t.key === oldKey ? { ...t, key: newKey, id: res.new_id, label: nextLabel } : t))
      );
      setDirtyTabs((prev) => {
        if (!(oldKey in prev)) return prev;
        const next = { ...prev, [newKey]: prev[oldKey] };
        delete next[oldKey];
        return next;
      });
      if (activeTabKey === oldKey) setActiveTabKey(newKey);
      if (renameModal.kind === "env" && activeEnv === renameModal.oldId) setActiveEnv(res.new_id);
      await loadWorkspace(projectId, false);
      setRenameModal(null);
    } catch (err: any) {
      setRenameError(err.message || "重命名失败");
    }
  };

  const handleCreateSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!createModal || !projectId) return;
    const val = createInput.trim();
    if (!val) {
      setCreateError("名称不能为空");
      return;
    }
    setCreateError("");
    try {
      if (createModal.kind === "folder") {
        const fp = createModal.prefix ? `${createModal.prefix}/${val}` : val;
        await api.createFlowFolder(projectId, fp);
        await loadWorkspace(projectId, false);
      } else if (createModal.kind === "flow") {
        const rawFid = (createModal.prefix ? `${createModal.prefix}/${val}` : val).replace(/\.(yaml|yml)$/i, "");
        const dupFlow = (tree?.flows || []).some(
          (f) => f.id.toLowerCase() === rawFid.toLowerCase()
        );
        if (dupFlow) {
          setCreateError(`流程已存在：${rawFid}（请换一个名称，避免覆盖已有流程）`);
          return;
        }
        const dupFolder = (tree?.flow_folders || []).some(
          (p) => p.toLowerCase() === rawFid.toLowerCase()
        );
        if (dupFolder) {
          setCreateError(`同名文件夹已存在：${rawFid}`);
          return;
        }
        const fid = rawFid;
        await api.saveFlow(projectId, {
          id: fid,
          name: fid,
          nodes: [],
          edges: [],
        });
        await loadWorkspace(projectId, false);
        openFlowTab(fid);
      } else if (createModal.kind === "script_folder") {
        const sp = createModal.prefix ? `${createModal.prefix}/${val}` : val;
        await api.createScriptFolder(projectId, sp);
        await loadWorkspace(projectId, false);
      } else if (createModal.kind === "script") {
        const lastSeg = val.split("/").pop() || "";
        const explicitExtMatch = lastSeg.match(/(\.[0-9A-Za-z][0-9A-Za-z0-9_-]{0,15})$/);
        const rawExt = (explicitExtMatch ? explicitExtMatch[1] : createScriptExt).trim().toLowerCase();
        const ext = rawExt.startsWith(".") ? rawExt : `.${rawExt}`;
        if (!/^\.[0-9A-Za-z][0-9A-Za-z0-9_-]{0,15}$/.test(ext)) {
          setCreateError("文件后缀格式不正确：仅支持字母、数字、下划线、横线，例如 .txt / .log");
          return;
        }
        const stemRaw = explicitExtMatch ? val.slice(0, -explicitExtMatch[1].length) : val;
        if (!stemRaw.trim()) {
          setCreateError("文件名不能为空");
          return;
        }
        const fullStem = createModal.prefix ? `${createModal.prefix}/${stemRaw}` : stemRaw;
        const targetName = ext === ".py" ? fullStem : `${fullStem}${ext}`;
        const targetRelPath = ext === ".py" ? `${fullStem}.py` : `${fullStem}${ext}`;
        const dupScript = (tree?.scripts || []).some((s) => {
          const rel = (s.rel_path || s.filename || "").toLowerCase();
          const canon = String(s.name || "").toLowerCase();
          return rel === targetRelPath.toLowerCase() || canon === targetName.toLowerCase();
        });
        if (dupScript) {
          setCreateError(`文件已存在：scripts/${targetRelPath}（不会覆盖已有文件）`);
          return;
        }
        const dupScriptFolder = (tree?.script_folders || []).some(
          (p) => p.toLowerCase() === fullStem.toLowerCase()
        );
        if (dupScriptFolder) {
          setCreateError(`同名文件夹已存在：scripts/${fullStem}`);
          return;
        }
        const base = fullStem.includes("/") ? fullStem.slice(fullStem.lastIndexOf("/") + 1) : fullStem;
        const template = buildScriptTemplate(ext, base);
        const saved = await api.saveScript(projectId, targetName, template, true);
        await loadWorkspace(projectId, false);
        openScriptTab(saved.name || targetName);
      } else if (createModal.kind === "env") {
        const clean = val.replace(/\.(yaml|yml)$/i, "").trim();
        if (!clean) {
          setCreateError("环境名称不能为空");
          return;
        }
        if ((tree?.environments || []).some((e) => e.name.toLowerCase() === clean.toLowerCase())) {
          setCreateError(`环境已存在：${clean}（不会覆盖已有环境配置）`);
          return;
        }
        await api.saveEnv(projectId, clean, { description: "", vars: {}, resources: {} });
        await loadWorkspace(projectId, false);
        openEnvTab(clean);
      }
      setCreateModal(null);
      setCreateInput("");
    } catch (err: any) {
      setCreateError(err.message || "创建失败");
    }
  };

  return (
    <div className="h-screen w-screen flex bg-white text-zinc-900 overflow-hidden">
      {/* Far-Left Activity Bar (clean light zinc rail, zero logo clutter) */}
      <nav className="w-11 shrink-0 bg-zinc-100/90 border-r border-zinc-200/90 text-zinc-400 flex flex-col items-center py-2 justify-between select-none">
        <div className="flex flex-col items-center gap-1 w-full">
          <button
            type="button"
            title="资源管理器"
            onClick={() => {
              if (activity === "explorer") {
                setExplorerOpen((v) => !v);
              } else {
                setActivity("explorer");
                setExplorerOpen(true);
              }
            }}
            className={`relative w-full h-10 flex items-center justify-center transition-colors ${
              activity === "explorer"
                ? "text-zinc-900"
                : "text-zinc-400 hover:text-zinc-700"
            }`}
          >
            {activity === "explorer" && (
              <span className="absolute left-0 top-2 bottom-2 w-0.5 bg-zinc-900 rounded-r" />
            )}
            <Files className="w-[18px] h-[18px]" />
          </button>

          <button
            type="button"
            title="插件与积木"
            onClick={() => setActivity("plugins")}
            className={`relative w-full h-10 flex items-center justify-center transition-colors ${
              activity === "plugins"
                ? "text-zinc-900"
                : "text-zinc-400 hover:text-zinc-700"
            }`}
          >
            {activity === "plugins" && (
              <span className="absolute left-0 top-2 bottom-2 w-0.5 bg-zinc-900 rounded-r" />
            )}
            <Puzzle className="w-[18px] h-[18px]" />
          </button>

          <button
            type="button"
            title="接口库"
            onClick={() => setActivity("interfaces")}
            className={`relative w-full h-10 flex items-center justify-center transition-colors ${
              activity === "interfaces"
                ? "text-zinc-900"
                : "text-zinc-400 hover:text-zinc-700"
            }`}
          >
            {activity === "interfaces" && (
              <span className="absolute left-0 top-2 bottom-2 w-0.5 bg-zinc-900 rounded-r" />
            )}
            <Database className="w-[18px] h-[18px]" />
          </button>

          {/* Dynamic Plugin-Gated Activity: Runs view appears ONLY when reporters plugin is enabled */}
          {reportersEnabled && (
            <button
              type="button"
              title="运行记录 (reporters 插件)"
              onClick={() => setActivity("runs")}
              className={`relative w-full h-10 flex items-center justify-center transition-colors ${
                activity === "runs"
                  ? "text-zinc-900"
                  : "text-zinc-400 hover:text-zinc-700"
              }`}
            >
              {activity === "runs" && (
                <span className="absolute left-0 top-2 bottom-2 w-0.5 bg-zinc-900 rounded-r" />
              )}
              <History className="w-[18px] h-[18px]" />
            </button>
          )}
        </div>

        {/* Bottom Settings Button */}
        <button
          type="button"
          title="设置"
          onClick={() => setActivity("settings")}
          className={`relative w-full h-10 flex items-center justify-center transition-colors ${
            activity === "settings"
              ? "text-zinc-900"
              : "text-zinc-400 hover:text-zinc-700"
          }`}
        >
          {activity === "settings" && (
            <span className="absolute left-0 top-2 bottom-2 w-0.5 bg-zinc-900 rounded-r" />
          )}
          <Settings className="w-[18px] h-[18px]" />
        </button>
      </nav>

      {/* Main Content Area */}
      {activity === "explorer" && (
        <div className="flex-1 min-w-0 flex overflow-hidden">
          {explorerOpen && (
            <>
          <ExplorerSidebar
            width={explorerWidth}
            projects={projects}
            projectId={projectId}
            onSelectProject={handleSelectProject}
            tree={tree}
            activeTabKey={activeTabKey}
            activeFlowId={activeTab?.kind === "flow" ? activeTab.id : null}
            onOpenFlow={openFlowTab}
            onNewFlowSession={openNewFlowSession}
            onOpenScript={openScriptTab}
            onOpenEnv={openEnvTab}
            activeRunEnv={activeEnv}
            harnessEnabled={harnessEnabled}
            activeSessionId={
              activeTab?.kind === "session"
                ? activeTab.id
                : activeTab?.kind === "flow"
                  ? tabSessions[activeTab.key] || null
                  : null
            }
            onOpenSession={openHarnessSession}
            onInsertSubflow={(flow) =>
              setPendingInsertSubflow({ flow, seq: Date.now() })
            }
            onCreateFlow={(folder) => {
              setCreateModal({ kind: "flow", prefix: folder || "" });
              setCreateInput("");
              setCreateError("");
            }}
            onCreateScript={(prefix) => {
              setCreateModal({ kind: "script", prefix: prefix || "" });
              setCreateInput("");
              setCreateScriptExt(".py");
              setCreateError("");
            }}
            onCreateFolder={(prefix) => {
              setCreateModal({ kind: "folder", prefix: prefix || "" });
              setCreateInput("");
              setCreateError("");
            }}
            onCreateScriptFolder={(prefix) => {
              setCreateModal({ kind: "script_folder", prefix: prefix || "" });
              setCreateInput("");
              setCreateError("");
            }}
            onCreateEnv={() => {
              setCreateModal({ kind: "env" });
              setCreateInput("");
              setCreateError("");
            }}
            onRenameItem={(kind, oldId) => {
              setRenameModal({ kind, oldId });
              setRenameInput(oldId);
              setRenameError("");
            }}
            onDeleteItem={handleDeleteItem}
            onDeleteFolder={handleDeleteFolder}
            onImportBundle={async (file) => {
              try {
                const fd = new FormData();
                fd.append("file", file);
                const qs = new URLSearchParams({ project_id: projectId, env: activeEnv || "" });
                const resp = await fetch(`/api/flow/import?${qs.toString()}`, { method: "POST", body: fd });
                const data = await resp.json();
                if (!resp.ok) throw new Error(data?.detail || "导入失败");
                setBundleReport(data);
                await loadWorkspace(projectId, false);
              } catch (err: any) {
                setBundleReport({
                  ok: false,
                  errors: [String(err?.message || err)],
                  warnings: [],
                  imported_files: [],
                  disabled_packs: [],
                  missing_vars: [],
                });
              }
            }}
            onExportBundle={(fid) => {
              const url = `/api/flow/export/${encodeURIComponent(fid)}?project_id=${encodeURIComponent(projectId)}`;
              const a = document.createElement("a");
              a.href = url;
              a.download = `${fid.replace(/\//g, "_")}.wirek.zip`;
              document.body.appendChild(a);
              a.click();
              document.body.removeChild(a);
            }}
            onRefresh={() => loadWorkspace(projectId, false)}
          />
          <ResizeHandle
            direction="horizontal"
            value={explorerWidth}
            min={180}
            max={440}
            onChange={setExplorerWidth}
          />
            </>
          )}

          {/* Center Multi-Tab Workbench + Bottom Output Panel */}
          <div className="flex-1 min-w-0 flex flex-col overflow-hidden">
            {/* VS Code Editor Tabs */}
            <div className="h-9 bg-zinc-100 border-b border-zinc-200 flex items-center overflow-x-auto shrink-0 select-none">
              {tabs.map((tab) => {
                const active = tab.key === activeTabKey;
                const isDirty = Boolean(dirtyTabs[tab.key]);
                const tabSessionId = tab.kind === "flow" ? tabSessions[tab.key] || "" : "";
                return (
                  <div
                    key={tab.key}
                    onClick={() => {
                      if (!canLeaveActiveTab(tab.key)) return;
                      setActiveTabKey(tab.key);
                    }}
                    title={
                      tab.kind === "flow"
                        ? tabSessionId
                          ? `flows/${tab.id}.yaml · session: ${tabSessionId}`
                          : `flows/${tab.id}.yaml`
                        : tab.kind === "script"
                        ? `scripts/${scriptRelPath(tab.id)}`
                        : tab.kind === "session"
                        ? `harness session: ${tab.id}`
                        : `environments/${tab.id}.yaml`
                    }
                    className={`group h-full px-3 flex items-center gap-2 border-r border-zinc-200/80 cursor-pointer text-xs shrink-0 transition-colors ${
                      active
                        ? tabSessionId
                          ? "bg-white text-zinc-900 font-medium border-t-2 border-t-violet-600"
                          : "bg-white text-zinc-900 font-medium border-t-2 border-t-zinc-900"
                        : "bg-zinc-100 text-zinc-600 hover:bg-zinc-50"
                    }`}
                  >
                    {tab.kind === "flow" ? (
                      <GitBranch className="w-3.5 h-3.5 text-blue-500 shrink-0" />
                    ) : tab.kind === "script" ? (
                      <FileCode2 className="w-3.5 h-3.5 text-amber-600 shrink-0" />
                    ) : tab.kind === "session" ? (
                      <Bot className="w-3.5 h-3.5 text-violet-600 shrink-0" />
                    ) : (
                      <Settings2 className="w-3.5 h-3.5 text-emerald-600 shrink-0" />
                    )}
                    <span className="truncate max-w-[160px]">{tab.label}</span>
                    {tabSessionId && (
                      <span
                        title={`当前加载会话: ${tabSessionId}`}
                        className="px-1.5 py-0.5 rounded bg-violet-50 border border-violet-200/80 text-violet-700 font-mono text-[10px] max-w-[110px] truncate shrink-0"
                      >
                        {tabSessionId}
                      </span>
                    )}
                    <button
                      type="button"
                      title={isDirty ? "有未保存修改 · 点击关闭" : "关闭标签"}
                      onClick={(e) => {
                        e.stopPropagation();
                        closeTab(tab.key);
                      }}
                      className="relative w-4 h-4 flex items-center justify-center rounded hover:bg-zinc-200 text-zinc-400 hover:text-zinc-700"
                    >
                      {isDirty && (
                        <span className="w-2 h-2 rounded-full bg-amber-500 group-hover:hidden" />
                      )}
                      <X
                        className={`w-3 h-3 ${
                          isDirty ? "hidden group-hover:block" : "opacity-60 group-hover:opacity-100"
                        }`}
                      />
                    </button>
                  </div>
                );
              })}
            </div>

            {/* Active Editor Pane */}
            <div className="flex-1 min-h-0 flex flex-col overflow-hidden">
              {activeTab?.kind === "flow" ? (
                <FlowCanvasPane
                  key={`${projectId}:${activeTab.id}:${tabSessions[activeTab.key] || "flow"}`}
                  projectId={projectId}
                  flowId={activeTab.id}
                  atoms={atoms}
                  packs={packs}
                  portLabels={portLabels}
                  allFlows={tree?.flows || []}
                  interfaces={tree?.interfaces || []}
                  environments={tree?.environments || []}
                  activeEnv={activeEnv}
                  onSelectEnv={setActiveEnv}
                  scriptActionMap={scriptActionMap}
                  harnessSessions={tree?.harness_sessions || []}
                  activeSessionId={tabSessions[activeTab.key] || null}
                  harnessLoadRequest={harnessLoadRequest}
                  harnessNewSessionRequest={harnessNewSessionRequest}
                  pendingInsertSubflow={pendingInsertSubflow}
                  onOpenFlowTab={openFlowTab}
                  onOpenScriptTab={openScriptTab}
                  onRunOutput={(out) => {
                    setLiveOutput(out);
                    if (out && Array.isArray(out.steps) && out.steps.length > 0) {
                      setOutputOpen(true);
                    }
                  }}
                  shortcuts={shortcuts}
                  fsTick={fsTick}
                  onDirtyChange={(d) => setTabDirty(activeTab.key, d)}
                  onSaved={() => loadWorkspace(projectId, false)}
                />
              ) : activeTab?.kind === "script" ? (
                <ScriptEditorPane
                  key={`${projectId}:${activeTab.id}`}
                  projectId={projectId}
                  scriptName={activeTab.id}
                  atoms={atoms}
                  fsTick={fsTick}
                  onDirtyChange={(d) => setTabDirty(activeTab.key, d)}
                  onSaved={() => loadWorkspace(projectId, false)}
                  onDeleted={(name) => {
                    closeTab(`script:${name}`, true);
                    loadWorkspace(projectId, false);
                  }}
                />
              ) : activeTab?.kind === "env" ? (
                <EnvEditorPane
                  key={`${projectId}:${activeTab.id}`}
                  projectId={projectId}
                  envName={activeTab.id}
                  isActiveRunEnv={activeEnv === activeTab.id}
                  onSetActiveRunEnv={setActiveEnv}
                  fsTick={fsTick}
                  onDirtyChange={(d) => setTabDirty(activeTab.key, d)}
                  onSaved={() => loadWorkspace(projectId, false)}
                  onDeleted={(name) => {
                    closeTab(`env:${name}`, true);
                    if (activeEnv === name) setActiveEnv("");
                    loadWorkspace(projectId, false);
                  }}
                />
              ) : activeTab?.kind === "session" ? (
                <HarnessSessionPane
                  key={`${projectId}:${activeTab.id}`}
                  projectId={projectId}
                  sessionId={activeTab.id}
                  fsTick={fsTick}
                  onOpenFlow={openFlowTab}
                />
              ) : (
                <div className="flex-1 flex flex-col items-center justify-center text-zinc-400 text-xs gap-2 bg-zinc-50/40">
                  <Files className="w-8 h-8 text-zinc-300" />
                  <div>从左侧目录树打开流程或脚本，或新建文件开始编辑</div>
                </div>
              )}
            </div>

            {/* Collapsible + Resizable Bottom Output Panel */}
            {outputOpen && (
              <ResizeHandle
                direction="vertical"
                invert
                value={outputHeight}
                min={120}
                max={460}
                onChange={setOutputHeight}
              />
            )}
            <OutputPanel
              output={liveOutput}
              open={outputOpen}
              height={outputHeight}
              onToggleOpen={() => setOutputOpen((v) => !v)}
              onClear={() => setLiveOutput(null)}
            />
          </div>
        </div>
      )}

      {activity === "plugins" && (
        <div className="flex-1 min-w-0 flex overflow-hidden bg-white">
          <PluginsView
            project={projects.find((p) => p.id === projectId) || null}
            packs={packs}
            atoms={atoms}
            onUpdated={async () => {
              const list = await api.listProjects();
              setProjects(list);
              await loadWorkspace(projectId, false);
            }}
            onToast={() => {}}
          />
        </div>
      )}

      {activity === "interfaces" && (
        <div className="flex-1 min-w-0 flex overflow-hidden bg-white">
          <InterfacesView
            projectId={projectId}
            projectName={projects.find((p) => p.id === projectId)?.name}
            activeEnv={activeEnv}
            environments={tree?.environments || []}
          />
        </div>
      )}

      {activity === "runs" && reportersEnabled && (
        <div className="flex-1 min-w-0 flex overflow-hidden">
          <RunsView projectId={projectId} refreshTick={0} />
        </div>
      )}

      {activity === "settings" && (
        <SettingsView
          project={projects.find((p) => p.id === projectId) || null}
          projects={projects}
          environments={tree?.environments || []}
          flowCount={tree?.flows?.length}
          scriptCount={tree?.scripts?.length}
          onProjectSaved={(updated) => {
            setProjects((prev) => prev.map((p) => (p.id === updated.id ? updated : p)));
            if (updated.default_env) setActiveEnv(updated.default_env);
          }}
          onProjectCreated={(created) => {
            setProjects((prev) => [...prev, created]);
            handleSelectProject(created.id);
            setActivity("explorer");
          }}
          onProjectDeleted={(deletedId) => {
            const next = projects.filter((p) => p.id !== deletedId);
            setProjects(next);
            if (next.length > 0) {
              handleSelectProject(next[0].id);
            }
            setActivity("explorer");
          }}
                    shortcuts={shortcuts}
            onChangeShortcuts={handleUpdateShortcuts}
          />
      )}

      {/* Clean Create Modal */}
      {createModal && (
        <div
          onClick={() => setCreateModal(null)}
          className="fixed inset-0 z-50 bg-zinc-900/30 backdrop-blur-[1px] flex items-center justify-center"
        >
          <form
            onClick={(e) => e.stopPropagation()}
            onSubmit={handleCreateSubmit}
            className="w-96 bg-white rounded-xl border border-zinc-200 shadow-2xl p-4 space-y-3"
          >
            <div className="text-sm font-semibold text-zinc-900">
              {createModal.kind === "flow"
                ? `新建流程${createModal.prefix ? ` (${createModal.prefix}/)` : ""}`
                : createModal.kind === "script"
                ? `新建文件${createModal.prefix ? ` (scripts/${createModal.prefix}/)` : " (scripts/)"}`
                : createModal.kind === "script_folder"
                ? `新建脚本文件夹${createModal.prefix ? ` (scripts/${createModal.prefix}/)` : " (scripts/)"}`
                : createModal.kind === "env"
                ? "新建运行环境"
                : `新建流程文件夹${createModal.prefix ? ` (${createModal.prefix}/)` : ""}`}
            </div>
            {createModal.kind === "script" && (
              <div className="space-y-1.5">
                <div className="text-[11px] text-zinc-500">
                  文件后缀：脚本后缀（.py/.sh/.js/.ps1/.bat/.cmd）会加载为积木；其他后缀按普通文本文件处理
                </div>
                <div className="flex items-center gap-1.5 flex-wrap">
                  {([".py", ".sh", ".js", ".ps1", ".bat", ".cmd", ".txt", ".md", ".json", ".log"] as const).map((extOpt) => {
                    const selectedExt = (createScriptExt.trim().toLowerCase().startsWith(".")
                      ? createScriptExt.trim().toLowerCase()
                      : `.${createScriptExt.trim().toLowerCase()}`);
                    return (
                      <button
                        key={extOpt}
                        type="button"
                        onClick={() => setCreateScriptExt(extOpt)}
                        className={`px-2 py-0.5 rounded-md text-[11px] font-mono border transition-colors ${
                          selectedExt === extOpt
                            ? "bg-zinc-900 text-white border-zinc-900"
                            : "bg-zinc-50 text-zinc-600 border-zinc-200 hover:bg-zinc-100"
                        }`}
                      >
                        {extOpt}
                      </button>
                    );
                  })}
                  <input
                    value={createScriptExt}
                    onChange={(e) => setCreateScriptExt(e.target.value)}
                    onFocus={(e) => e.currentTarget.select()}
                    placeholder="自定义如 .yaml"
                    aria-label="自定义文件后缀"
                    className="w-28 px-2 py-0.5 rounded-md text-[11px] font-mono border border-zinc-200 bg-white focus:outline-none focus:ring-1 focus:ring-indigo-500"
                  />
                </div>
              </div>
            )}
            <input
              autoFocus
              value={createInput}
              onChange={(e) => setCreateInput(e.target.value)}
              placeholder={
                createModal.kind === "flow"
                  ? "例如 common/auth 或 main_pipeline（自动补全 .yaml）"
                  : createModal.kind === "script"
                  ? "例如 utils/pid_ops、notes/readme.md 或 data.json"
                  : createModal.kind === "script_folder"
                  ? "例如 utils 或 vision/helpers"
                  : createModal.kind === "env"
                  ? "例如 dev / staging / prod"
                  : "例如 common 或 pipelines"
              }
              className="w-full px-3 py-2 text-xs font-mono border border-zinc-300 rounded-lg focus:outline-none focus:ring-2 focus:ring-indigo-500"
            />
            {createError && <div className="text-xs text-rose-600">{createError}</div>}
            <div className="flex justify-end gap-2 pt-1">
              <button
                type="button"
                onClick={() => setCreateModal(null)}
                className="px-3 py-1.5 text-xs rounded-lg border border-zinc-200 text-zinc-600 hover:bg-zinc-50"
              >
                取消
              </button>
              <button
                type="submit"
                className="px-3.5 py-1.5 text-xs rounded-lg bg-zinc-900 text-white font-medium hover:bg-zinc-800"
              >
                创建
              </button>
            </div>
          </form>
        </div>
      )}
      {/* Clean Rename Modal */}
      {bundleReport && (
        <div
          onClick={() => setBundleReport(null)}
          className="fixed inset-0 z-50 bg-zinc-900/30 backdrop-blur-[1px] flex items-center justify-center p-4"
        >
          <div
            onClick={(e) => e.stopPropagation()}
            className="w-full max-w-lg bg-white rounded-xl border border-zinc-200 shadow-2xl p-5 space-y-3 text-xs"
          >
            <div className="flex items-center justify-between">
              <div className="text-sm font-semibold text-zinc-900">
                Flow 分享包导入{bundleReport.ok ? "完成" : "预检发现问题"}
              </div>
              <span
                className={`px-2 py-0.5 rounded-full text-[11px] font-medium ${
                  bundleReport.ok
                    ? "bg-emerald-50 text-emerald-700 border border-emerald-200"
                    : "bg-amber-50 text-amber-700 border border-amber-200"
                }`}
              >
                {bundleReport.ok ? "校验通过" : "需处理依赖"}
              </span>
            </div>
            {bundleReport.imported_files?.length > 0 && (
              <div className="space-y-1">
                <div className="text-zinc-500 font-medium">已导入文件（{bundleReport.imported_files.length}）</div>
                <div className="max-h-28 overflow-y-auto rounded-lg bg-zinc-50 border border-zinc-200/80 p-2 font-mono text-[11px] text-zinc-700 space-y-0.5">
                  {bundleReport.imported_files.map((f: string) => (
                    <div key={f}>{f}</div>
                  ))}
                </div>
              </div>
            )}
            {bundleReport.disabled_packs?.length > 0 && (
              <div className="rounded-lg bg-amber-50 border border-amber-200 px-3 py-2 text-amber-800">
                未启用的依赖插件：<span className="font-mono">{bundleReport.disabled_packs.join(", ")}</span>
              </div>
            )}
            {bundleReport.missing_vars?.length > 0 && (
              <div className="rounded-lg bg-sky-50 border border-sky-200 px-3 py-2 text-sky-800">
                当前环境缺少变量：<span className="font-mono">{bundleReport.missing_vars.join(", ")}</span>
              </div>
            )}
            {bundleReport.errors?.length > 0 && (
              <div className="rounded-lg bg-rose-50 border border-rose-200 px-3 py-2 text-rose-700 space-y-0.5">
                {bundleReport.errors.map((e: string, i: number) => (
                  <div key={i}>{e}</div>
                ))}
              </div>
            )}
            {bundleReport.warnings?.length > 0 && (
              <div className="rounded-lg bg-zinc-50 border border-zinc-200 px-3 py-2 text-zinc-600 space-y-0.5">
                {bundleReport.warnings.map((w: string, i: number) => (
                  <div key={i}>• {w}</div>
                ))}
              </div>
            )}
            <div className="flex justify-end gap-2 pt-1">
              <button
                type="button"
                onClick={() => setBundleReport(null)}
                className="px-3 py-1.5 rounded-lg border border-zinc-200 text-zinc-600 hover:bg-zinc-50"
              >
                关闭
              </button>
              {bundleReport.root_flow_id && (
                <button
                  type="button"
                  onClick={() => {
                    const fid = bundleReport.root_flow_id;
                    setBundleReport(null);
                    openFlowTab(fid);
                  }}
                  className="px-3.5 py-1.5 rounded-lg bg-zinc-900 text-white font-medium hover:bg-zinc-800"
                >
                  打开流程
                </button>
              )}
            </div>
          </div>
        </div>
      )}
      {renameModal && (
        <div
          onClick={() => setRenameModal(null)}
          className="fixed inset-0 z-50 bg-zinc-900/30 backdrop-blur-[1px] flex items-center justify-center"
        >
          <form
            onClick={(e) => e.stopPropagation()}
            onSubmit={handleRenameSubmit}
            className="w-96 bg-white rounded-xl border border-zinc-200 shadow-2xl p-4 space-y-3"
          >
            <div className="text-sm font-semibold text-zinc-900">
              重命名 ({renameModal.oldId})
            </div>
            <input
              autoFocus
              value={renameInput}
              onChange={(e) => setRenameInput(e.target.value)}
              className="w-full px-3 py-2 text-xs font-mono border border-zinc-300 rounded-lg focus:outline-none focus:ring-2 focus:ring-zinc-400"
            />
            {renameError && <div className="text-xs text-rose-600">{renameError}</div>}
            <div className="flex justify-end gap-2 pt-1">
              <button
                type="button"
                onClick={() => setRenameModal(null)}
                className="px-3 py-1.5 text-xs rounded-lg border border-zinc-200 text-zinc-600 hover:bg-zinc-50"
              >
                取消
              </button>
              <button
                type="submit"
                className="px-3.5 py-1.5 text-xs rounded-lg bg-zinc-900 text-white font-medium hover:bg-zinc-800"
              >
                确认
              </button>
            </div>
          </form>
        </div>
      )}
    </div>
  );
}

export default App;
