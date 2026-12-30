import React from "react";

export interface WorkbenchTabRendererProps {
  projectId: string;
  tab: { key: string; kind: string; id: string; title: string; meta?: Record<string, any> };
  onDirtyChange: (dirty: boolean) => void;
}

export type WorkbenchTabRenderer = React.FC<WorkbenchTabRendererProps>;

const _tabRegistry = new Map<string, WorkbenchTabRenderer>();

export function registerTabRenderer(kind: string, renderer: WorkbenchTabRenderer): void {
  const k = String(kind || "").trim();
  if (!k) return;
  _tabRegistry.set(k, renderer);
}

export function getTabRenderer(kind: string): WorkbenchTabRenderer | undefined {
  return _tabRegistry.get(String(kind || "").trim());
}

export function listRegisteredTabKinds(): string[] {
  return Array.from(_tabRegistry.keys());
}
