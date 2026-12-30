import React from "react";
import {
  DecisionAnchorState,
  ManualDecidePopover,
  PendingDecisionState,
} from "../components/flow/ManualDecidePopover";

export interface PromptRendererProps {
  pendingDecision: PendingDecisionState & { kind?: string };
  decisionAnchor: DecisionAnchorState;
  decisionChoice: string;
  setDecisionChoice: (val: string) => void;
  decisionComment: string;
  setDecisionComment: (val: string) => void;
  decisionSubmitting: boolean;
  onSubmit: (action: "confirm" | "reject") => void;
}

export type PromptRendererComponent = React.FC<PromptRendererProps>;

const _promptRegistry = new Map<string, PromptRendererComponent>();

export function registerPromptRenderer(kind: string, component: PromptRendererComponent): void {
  const k = String(kind || "").trim();
  if (!k) return;
  _promptRegistry.set(k, component);
}

export function getPromptRenderer(kind?: string): PromptRendererComponent {
  const k = String(kind || "decision").trim();
  return _promptRegistry.get(k) || ManualDecidePopover;
}

export function listRegisteredPromptKinds(): string[] {
  return Array.from(_promptRegistry.keys());
}

registerPromptRenderer("decision", ManualDecidePopover);
