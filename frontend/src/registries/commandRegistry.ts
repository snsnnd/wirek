/**
 * 命令与快捷键注册表（Command & Keybinding Registry）：
 * 统一管理全局/画布/节点级命令的默认键位、作用域、分类与快捷键冲突检测，
 * 供快捷键设置页、画布键盘监听与右键菜单 <kbd> 提示共享同一数据源。
 */
export type CommandScope = "global" | "canvas" | "node";
export type CommandCategory = "编辑" | "画布" | "运行" | "视图" | "插件";

export interface CommandSpec {
  id: string;
  label: string;
  description: string;
  scope: CommandScope;
  category: CommandCategory;
  defaultShortcut: string;
  order?: number;
}

const _COMMANDS = new Map<string, CommandSpec>();

export function registerCommand(spec: CommandSpec): void {
  if (!spec.id) return;
  _COMMANDS.set(spec.id, spec);
}

export function unregisterCommand(id: string): void {
  _COMMANDS.delete(id);
}

export function getCommand(id: string): CommandSpec | undefined {
  return _COMMANDS.get(id);
}

export function listCommands(scope?: CommandScope): CommandSpec[] {
  const arr = Array.from(_COMMANDS.values()).filter((c) => !scope || c.scope === scope);
  arr.sort((a, b) => (a.order ?? 50) - (b.order ?? 50));
  return arr;
}

export function getDefaultCommandShortcuts(): Record<string, string> {
  const out: Record<string, string> = {};
  for (const c of _COMMANDS.values()) {
    out[c.id] = c.defaultShortcut;
  }
  return out;
}

/** 检测同作用域（或与 global 重叠）的快捷键冲突，返回 { commandId: 冲突的命令名称列表 }。 */
export function findShortcutConflicts(
  bindings: Record<string, string>
): Record<string, string[]> {
  const conflicts: Record<string, string[]> = {};
  const specs = listCommands();
  for (let i = 0; i < specs.length; i++) {
    const a = specs[i];
    const ka = String(bindings[a.id] ?? a.defaultShortcut ?? "").trim().toLowerCase();
    if (!ka) continue;
    for (let j = i + 1; j < specs.length; j++) {
      const b = specs[j];
      const kb = String(bindings[b.id] ?? b.defaultShortcut ?? "").trim().toLowerCase();
      if (!kb || ka !== kb) continue;
      const scopeOverlap = a.scope === b.scope || a.scope === "global" || b.scope === "global";
      if (!scopeOverlap) continue;
      (conflicts[a.id] ||= []).push(b.label);
      (conflicts[b.id] ||= []).push(a.label);
    }
  }
  return conflicts;
}

// --- 注册内置 17 项核心命令 ---
const BUILTIN_COMMANDS: CommandSpec[] = [
  { id: "quickAdd", label: "快速添加积木 / 子流程", description: "在画布光标附近弹出积木与子流程搜索框（画布空白处双击也可唤出）", scope: "canvas", category: "编辑", defaultShortcut: "/", order: 10 },
  { id: "save", label: "保存当前文件", description: "保存当前打开的流程、脚本或环境配置文件", scope: "global", category: "编辑", defaultShortcut: "Mod+S", order: 20 },
  { id: "undo", label: "画布撤销", description: "撤销上一次节点移动、连线或增删操作", scope: "canvas", category: "编辑", defaultShortcut: "Mod+Z", order: 30 },
  { id: "redo", label: "画布重做", description: "恢复已撤销的画布编辑操作", scope: "canvas", category: "编辑", defaultShortcut: "Mod+Shift+Z", order: 40 },
  { id: "toggleExplorer", label: "折叠 / 展开目录树", description: "切换左侧资源管理器显隐，获得纯净全画布视野", scope: "global", category: "视图", defaultShortcut: "Mod+B", order: 50 },
  { id: "runFlow", label: "运行当前流程", description: "立即运行当前流程（等同于右上角「运行」按钮）", scope: "canvas", category: "运行", defaultShortcut: "Mod+Enter", order: 60 },
  { id: "stopRun", label: "停止当前运行", description: "运行过程中停止当前任务（等同于右上角「停止」按钮）", scope: "canvas", category: "运行", defaultShortcut: "Mod+.", order: 70 },
  { id: "deleteNode", label: "删除选中节点 / 连线", description: "移除当前画布上选中的节点及其连线；若选中连线则删除该连线", scope: "node", category: "编辑", defaultShortcut: "Delete", order: 80 },
  { id: "duplicateNode", label: "复制选中节点", description: "复制当前选中的节点及其参数", scope: "node", category: "编辑", defaultShortcut: "Mod+D", order: 90 },
  { id: "autoLayout", label: "自动整理布局", description: "使用 ELK 重新整理当前画布节点布局", scope: "canvas", category: "画布", defaultShortcut: "Mod+Shift+L", order: 100 },
  { id: "fitView", label: "适应画布（居中显示全部节点）", description: "缩放并平移画布，使所有节点完整显示在视野中", scope: "canvas", category: "画布", defaultShortcut: "Shift+F", order: 110 },
  { id: "flowSettings", label: "流程设置（模式 / 数据表 / 变量）", description: "快速打开或收起当前流程的运行模式、数据表与变量设置面板", scope: "canvas", category: "视图", defaultShortcut: "Mod+,", order: 120 },
  { id: "flipHorizontal", label: "水平翻转选中节点", description: "仅翻转选中节点自身的输入/输出端口方向，节点位置保持不变", scope: "node", category: "画布", defaultShortcut: "Shift+H", order: 130 },
  { id: "flipVertical", label: "垂直翻转选中节点", description: "仅翻转选中节点自身的能力/钩子端口上下位置，节点位置保持不变", scope: "node", category: "画布", defaultShortcut: "Shift+V", order: 140 },
  { id: "flipCanvasHorizontal", label: "水平翻转画布", description: "水平镜像翻转整张画布的节点布局与端口方向", scope: "canvas", category: "画布", defaultShortcut: "Mod+Shift+H", order: 150 },
  { id: "flipCanvasVertical", label: "垂直翻转画布", description: "垂直镜像翻转整张画布的节点布局与端口方向", scope: "canvas", category: "画布", defaultShortcut: "Mod+Shift+V", order: 160 },
  { id: "toggleOutput", label: "折叠 / 展开底部输出栏", description: "快速切换底部运行日志与输出面板显隐", scope: "global", category: "视图", defaultShortcut: "Mod+`", order: 170 },
];

for (const cmd of BUILTIN_COMMANDS) {
  registerCommand(cmd);
}
