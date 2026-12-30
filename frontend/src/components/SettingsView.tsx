import React, { useEffect, useState } from "react";
import { Keyboard, Plus, RotateCcw, Save, Trash2 } from "lucide-react";
import { api, ProjectSummary } from "../api";
import { Select } from "./Select";
import { findShortcutConflicts } from "../registries/commandRegistry";
import { listSettingsSections } from "../registries/settingsSectionRegistry";
import {
  DEFAULT_SHORTCUTS,
  eventToShortcut,
  formatShortcut,
  SHORTCUT_ITEMS,
  ShortcutConfig,
} from "../shortcuts";

export interface SettingsViewProps {
  project: ProjectSummary | null;
  projects: ProjectSummary[];
  environments: Array<{ name: string; description?: string }>;
  flowCount?: number;
  scriptCount?: number;
  shortcuts: ShortcutConfig;
  onChangeShortcuts: (next: ShortcutConfig) => void;
  onProjectSaved: (updated: ProjectSummary) => void;
  onProjectCreated: (created: ProjectSummary) => void;
  onProjectDeleted: (deletedId: string) => void;
}

export const SettingsView: React.FC<SettingsViewProps> = ({
  project,
  projects,
  environments,
  flowCount,
  scriptCount,
  shortcuts,
  onChangeShortcuts,
  onProjectSaved,
  onProjectCreated,
  onProjectDeleted,
}) => {
  const [section, setSection] = useState<string>("project");
  const pluginSections = listSettingsSections();
  const activePluginSection = pluginSections.find((s) => s.id === section) || null;
  const shortcutConflicts = findShortcutConflicts(shortcuts as unknown as Record<string, string>);
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [defaultEnv, setDefaultEnv] = useState("");
  const [saving, setSaving] = useState(false);
  const [toast, setToast] = useState("");

  const [newId, setNewId] = useState("");
  const [newName, setNewName] = useState("");
  const [creating, setCreating] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);

  // Keybinding recording state
  const [recordingId, setRecordingId] = useState<keyof ShortcutConfig | null>(null);

  useEffect(() => {
    setName(project?.name || "");
    setDescription(project?.description || "");
    setDefaultEnv(project?.default_env || "");
    setConfirmDelete(false);
  }, [project]);

  useEffect(() => {
    if (!recordingId) return;
    const onKeyDown = (e: KeyboardEvent) => {
      e.preventDefault();
      e.stopPropagation();
      if (e.key === "Escape") {
        setRecordingId(null);
        return;
      }
      const combo = eventToShortcut(e);
      if (!combo) return;
      onChangeShortcuts({ ...shortcuts, [recordingId]: combo });
      setRecordingId(null);
      showToast(`已更新快捷键为 ${formatShortcut(combo)}`);
    };
    window.addEventListener("keydown", onKeyDown, true);
    return () => window.removeEventListener("keydown", onKeyDown, true);
  }, [recordingId, shortcuts, onChangeShortcuts]);

  const showToast = (msg: string) => {
    setToast(msg);
    setTimeout(() => setToast((cur) => (cur === msg ? "" : cur)), 2500);
  };

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!project) return;
    setSaving(true);
    try {
      const updated = await api.saveProject({
        ...project,
        id: project.id,
        name: name.trim() || project.id,
        description: description.trim(),
        default_env: defaultEnv,
      });
      onProjectSaved(updated);
      showToast("项目设置已保存");
    } catch (err: any) {
      showToast(`保存失败: ${err.message}`);
    } finally {
      setSaving(false);
    }
  };

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    const id = newId.trim();
    if (!id) {
      showToast("请输入项目 ID");
      return;
    }
    setCreating(true);
    try {
      const created = await api.saveProject({
        id,
        name: newName.trim() || id,
        description: "",
        default_env: "",
        enabled_plugins: ["control", "logic"],
      });
      setNewId("");
      setNewName("");
      onProjectCreated(created);
      showToast(`已创建项目 ${created.name}`);
    } catch (err: any) {
      showToast(`创建失败: ${err.message}`);
    } finally {
      setCreating(false);
    }
  };

  const handleDelete = async () => {
    if (!project) return;
    try {
      await fetch(`/api/projects/${encodeURIComponent(project.id)}`, { method: "DELETE" });
      onProjectDeleted(project.id);
      setConfirmDelete(false);
    } catch (err: any) {
      showToast(`删除失败: ${err.message}`);
    }
  };

  return (
    <div className="flex-1 h-full flex overflow-hidden bg-white">
      {/* Left Settings Category Rail */}
      <aside className="w-52 shrink-0 border-r border-zinc-200/80 bg-zinc-50/50 p-3 space-y-1">
        <div className="px-2.5 py-1.5 text-[11px] font-semibold uppercase tracking-wider text-zinc-400">
          设置
        </div>
        <button
          type="button"
          onClick={() => setSection("project")}
          className={`w-full text-left px-3 py-2 rounded-lg text-xs font-medium transition-colors ${
            section === "project"
              ? "bg-zinc-900 text-white"
              : "text-zinc-600 hover:bg-zinc-200/60"
          }`}
        >
          项目与工作区
        </button>
        <button
          type="button"
          onClick={() => setSection("shortcuts")}
          className={`w-full text-left px-3 py-2 rounded-lg text-xs font-medium inline-flex items-center gap-2 transition-colors ${
            section === "shortcuts"
              ? "bg-zinc-900 text-white"
              : "text-zinc-600 hover:bg-zinc-200/60"
          }`}
        >
          <Keyboard className="w-3.5 h-3.5" />
          快捷键
        </button>
        {pluginSections.map((ps) => (
          <button
            key={ps.id}
            type="button"
            onClick={() => setSection(ps.id)}
            className={`w-full text-left px-3 py-2 rounded-lg text-xs font-medium whitespace-nowrap truncate transition-colors ${
              section === ps.id
                ? "bg-zinc-900 !text-white"
                : "text-zinc-600 hover:bg-zinc-200/60"
            }`}
          >
            {ps.label}
          </button>
        ))}
      </aside>

      {/* Right Settings Content */}
      <div className="flex-1 overflow-y-auto">
        <div className="max-w-2xl mx-auto px-8 py-8 space-y-8">
          {/* Header */}
          <div className="flex items-center justify-between pb-4 border-b border-zinc-200/80">
            <div>
              <h1 className="text-base font-semibold text-zinc-900">
                {section === "project"
                  ? "项目与工作区"
                  : section === "shortcuts"
                  ? "快捷键设置"
                  : activePluginSection?.label || "插件设置"}
              </h1>
              <p className="text-xs text-zinc-500 mt-0.5">
                {section === "project"
                  ? "管理当前项目配置与工作区项目"
                  : section === "shortcuts"
                  ? "点击任意按键即可重新录制快捷键，按 Esc 取消录制（已启用同作用域冲突检测）"
                  : "管理插件提供的扩展配置与账号授权"}
              </p>
            </div>
            {toast && (
              <span className="px-2.5 py-1 rounded-md bg-zinc-900 text-white text-xs">{toast}</span>
            )}
          </div>

          {activePluginSection ? (
            <div>{activePluginSection.render()}</div>
          ) : section === "shortcuts" ? (
            <div className="space-y-4">
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-2">
                  <div className="text-xs font-semibold text-zinc-700">工作台全局与画布快捷键</div>
                  {Object.keys(shortcutConflicts).length > 0 && (
                    <span className="px-2 py-0.5 rounded bg-amber-50 border border-amber-200 text-[10px] text-amber-700">
                      检测到 {Object.keys(shortcutConflicts).length} 项键位冲突
                    </span>
                  )}
                </div>
                <button
                  type="button"
                  onClick={() => {
                    onChangeShortcuts({ ...DEFAULT_SHORTCUTS });
                    setRecordingId(null);
                    showToast("已恢复默认快捷键");
                  }}
                  className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg border border-zinc-200 text-xs text-zinc-600 hover:bg-zinc-50"
                >
                  <RotateCcw className="w-3 h-3" />
                  恢复默认
                </button>
              </div>

              <div className="rounded-xl border border-zinc-200/90 divide-y divide-zinc-200/70 bg-white overflow-hidden">
                {SHORTCUT_ITEMS.map((item) => {
                  const isRec = recordingId === item.id;
                  return (
                    <div
                      key={item.id}
                      className="px-4 py-3.5 flex items-center justify-between gap-4 hover:bg-zinc-50/60"
                    >
                      <div className="min-w-0">
                        <div className="text-xs font-medium text-zinc-900">{item.label}</div>
                        <div className="text-[11px] text-zinc-500 mt-0.5">{item.description}</div>
                      </div>
                      <button
                        type="button"
                        onClick={() => setRecordingId(isRec ? null : item.id)}
                        className={`shrink-0 px-3 py-1.5 rounded-lg text-xs font-mono border transition-colors ${
                          isRec
                            ? "bg-indigo-600 text-white border-indigo-600 animate-pulse"
                            : "bg-zinc-50 text-zinc-800 border-zinc-200 hover:border-zinc-400"
                        }`}
                      >
                        {isRec ? "请按下新快捷键..." : formatShortcut(shortcuts[item.id])}
                      </button>
                    </div>
                  );
                })}
              </div>

              <div className="text-[11px] text-zinc-400 leading-relaxed">
                提示：快捷添加积木除了使用快捷键外，也可以直接在画布空白处双击唤出；在节点上点击右键可快速打开属性、进入子流程或复制/删除节点。
              </div>
            </div>
          ) : (
            <>
              {/* Current Project Settings */}
              {project && (
                <form onSubmit={handleSave} className="space-y-4">
                  <div className="text-xs font-semibold text-zinc-700">当前项目</div>
                  <div className="p-5 rounded-xl border border-zinc-200/90 bg-zinc-50/40 space-y-4">
                    <div className="grid grid-cols-2 gap-4">
                      <div className="space-y-1.5">
                        <label className="text-[11px] font-medium text-zinc-600">项目 ID</label>
                        <div className="px-3 py-2 text-xs font-mono bg-zinc-100/80 border border-zinc-200 rounded-lg text-zinc-500">
                          {project.id}
                        </div>
                      </div>
                      <div className="space-y-1.5">
                        <label className="text-[11px] font-medium text-zinc-600">显示名称</label>
                        <input
                          value={name}
                          onChange={(e) => setName(e.target.value)}
                          className="w-full px-3 py-2 text-xs bg-white border border-zinc-200 rounded-lg focus:outline-none focus:ring-1 focus:ring-zinc-400"
                        />
                      </div>
                    </div>

                    <div className="space-y-1.5">
                      <label className="text-[11px] font-medium text-zinc-600">项目说明</label>
                      <input
                        value={description}
                        onChange={(e) => setDescription(e.target.value)}
                        placeholder="简要描述该项目用途"
                        className="w-full px-3 py-2 text-xs bg-white border border-zinc-200 rounded-lg focus:outline-none focus:ring-1 focus:ring-zinc-400"
                      />
                    </div>

                    <div className="space-y-1.5">
                      <label className="text-[11px] font-medium text-zinc-600">默认运行环境</label>
                      <Select
                        value={defaultEnv}
                        onChange={setDefaultEnv}
                        ariaLabel="默认运行环境"
                        options={[
                          { value: "", label: "不指定（使用默认空环境）" },
                          ...environments.map((ev) => ({
                            value: ev.name,
                            label: `${ev.name}.yaml ${ev.description ? `(${ev.description})` : ""}`,
                          })),
                        ]}
                        className="w-full px-3 py-2 text-xs font-mono bg-white border border-zinc-200 rounded-lg transition-colors hover:border-zinc-300 focus:outline-none focus:ring-2 focus:ring-indigo-500/20 focus:border-indigo-400"
                      />
                    </div>

                    <div className="pt-2 flex items-center justify-between border-t border-zinc-200/70">
                      <div className="text-[11px] text-zinc-400">
                        已启用 {project.enabled_plugins?.length || 0} 个插件 ·{" "}
                        {flowCount ?? project.flow_count ?? 0} 个流程 ·{" "}
                        {scriptCount ?? project.script_count ?? 0} 个脚本
                      </div>
                      <button
                        type="submit"
                        disabled={saving}
                        className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-lg bg-zinc-900 text-white text-xs font-medium hover:bg-zinc-800 disabled:opacity-50"
                      >
                        <Save className="w-3.5 h-3.5" />
                        {saving ? "保存中..." : "保存设置"}
                      </button>
                    </div>
                  </div>
                </form>
              )}

              {/* Create New Project */}
              <form onSubmit={handleCreate} className="space-y-3">
                <div className="text-xs font-semibold text-zinc-700">新建项目</div>
                <div className="p-4 rounded-xl border border-zinc-200/90 bg-white flex items-end gap-3">
                  <div className="flex-1 space-y-1">
                    <label className="text-[11px] text-zinc-500">项目 ID（英文/数字/下划线）</label>
                    <input
                      value={newId}
                      onChange={(e) => setNewId(e.target.value)}
                      placeholder="例如 motor_ctrl"
                      className="w-full px-3 py-1.5 text-xs font-mono border border-zinc-200 rounded-lg focus:outline-none focus:ring-1 focus:ring-zinc-400"
                    />
                  </div>
                  <div className="flex-1 space-y-1">
                    <label className="text-[11px] text-zinc-500">显示名称</label>
                    <input
                      value={newName}
                      onChange={(e) => setNewName(e.target.value)}
                      placeholder="例如 电机控制项目"
                      className="w-full px-3 py-1.5 text-xs border border-zinc-200 rounded-lg focus:outline-none focus:ring-1 focus:ring-zinc-400"
                    />
                  </div>
                  <button
                    type="submit"
                    disabled={creating}
                    className="inline-flex items-center gap-1 px-3.5 py-1.5 rounded-lg border border-zinc-300 bg-white text-xs font-medium text-zinc-800 hover:bg-zinc-50 shrink-0"
                  >
                    <Plus className="w-3.5 h-3.5" />
                    创建
                  </button>
                </div>
              </form>

              {/* Danger Zone */}
              {project && projects.length > 1 && (
                <div className="space-y-2.5 pt-2">
                  <div className="text-xs font-semibold text-rose-600">危险操作</div>
                  <div className="p-4 rounded-xl border border-rose-200/80 bg-rose-50/30 flex items-center justify-between gap-4">
                    <div>
                      <div className="text-xs font-medium text-zinc-800">删除当前项目 ({project.id})</div>
                      <div className="text-[11px] text-zinc-500 mt-0.5">
                        将移除该项目目录及其下的流程、脚本和环境配置，不可恢复
                      </div>
                    </div>
                    {confirmDelete ? (
                      <div className="flex items-center gap-2 shrink-0">
                        <button
                          type="button"
                          onClick={() => setConfirmDelete(false)}
                          className="px-2.5 py-1.5 rounded-lg border border-zinc-200 bg-white text-xs text-zinc-600"
                        >
                          取消
                        </button>
                        <button
                          type="button"
                          onClick={handleDelete}
                          className="px-3 py-1.5 rounded-lg bg-rose-600 text-white text-xs font-medium hover:bg-rose-700"
                        >
                          确认删除
                        </button>
                      </div>
                    ) : (
                      <button
                        type="button"
                        onClick={() => setConfirmDelete(true)}
                        className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg border border-rose-200 bg-white text-rose-600 text-xs font-medium hover:bg-rose-50 shrink-0"
                      >
                        <Trash2 className="w-3.5 h-3.5" />
                        删除项目
                      </button>
                    )}
                  </div>
                </div>
              )}
            </>
          )}
        </div>
      </div>
    </div>
  );
};
