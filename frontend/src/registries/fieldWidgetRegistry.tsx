import React from "react";

export interface FieldWidgetProps {
  name: string;
  value: any;
  onChange: (val: any) => void;
  schema: Record<string, any>;
  disabled?: boolean;
}

export type FieldWidgetComponent = React.FC<FieldWidgetProps>;

const _widgetRegistry = new Map<string, FieldWidgetComponent>();

export function registerFieldWidget(widgetName: string, component: FieldWidgetComponent): void {
  const k = String(widgetName || "").trim();
  if (!k) return;
  _widgetRegistry.set(k, component);
}

export function getFieldWidget(widgetName: string): FieldWidgetComponent | undefined {
  return _widgetRegistry.get(String(widgetName || "").trim());
}

export function listRegisteredFieldWidgets(): string[] {
  return Array.from(_widgetRegistry.keys());
}

const TextFieldWidget: FieldWidgetComponent = ({ value, onChange, schema, disabled }) => (
  <input
    type="text"
    disabled={disabled}
    value={value ?? ""}
    placeholder={schema?.description || ""}
    onChange={(e) => onChange(e.target.value)}
    className="w-full px-2.5 py-1.5 text-xs font-mono border border-zinc-200 rounded-md bg-white focus:outline-none focus:ring-1 focus:ring-indigo-500"
  />
);

const NumberFieldWidget: FieldWidgetComponent = ({ value, onChange, schema, disabled }) => (
  <input
    type="number"
    disabled={disabled}
    value={value ?? ""}
    min={schema?.minimum}
    max={schema?.maximum}
    onChange={(e) => {
      const raw = e.target.value;
      onChange(raw === "" ? undefined : Number(raw));
    }}
    className="w-full px-2.5 py-1.5 text-xs font-mono border border-zinc-200 rounded-md bg-white focus:outline-none focus:ring-1 focus:ring-indigo-500"
  />
);

const BooleanFieldWidget: FieldWidgetComponent = ({ value, onChange, disabled }) => (
  <label className="inline-flex items-center gap-2 text-xs text-zinc-700 cursor-pointer">
    <input
      type="checkbox"
      disabled={disabled}
      checked={Boolean(value)}
      onChange={(e) => onChange(e.target.checked)}
      className="rounded border-zinc-300 text-indigo-600 focus:ring-indigo-500"
    />
    <span>{value ? "开启" : "关闭"}</span>
  </label>
);

const TextareaFieldWidget: FieldWidgetComponent = ({ value, onChange, schema, disabled }) => (
  <textarea
    rows={3}
    disabled={disabled}
    value={value ?? ""}
    placeholder={schema?.description || ""}
    onChange={(e) => onChange(e.target.value)}
    className="w-full px-2.5 py-1.5 text-xs font-mono border border-zinc-200 rounded-md bg-white focus:outline-none focus:ring-1 focus:ring-indigo-500"
  />
);

registerFieldWidget("text", TextFieldWidget);
registerFieldWidget("number", NumberFieldWidget);
registerFieldWidget("boolean", BooleanFieldWidget);
registerFieldWidget("textarea", TextareaFieldWidget);
