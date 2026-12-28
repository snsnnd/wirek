import { useEffect, useRef } from "react";
import { EditorState } from "@codemirror/state";
import { EditorView, keymap } from "@codemirror/view";
import { basicSetup } from "codemirror";
import { python } from "@codemirror/lang-python";

interface CodeEditorProps {
  value: string;
  onChange: (next: string) => void;
  onSave?: () => void;
  height?: string;
  language?: string;
}

export function CodeEditor({
  value,
  onChange,
  onSave,
  height = "100%",
  language = "python",
}: CodeEditorProps) {
  const hostRef = useRef<HTMLDivElement | null>(null);
  const viewRef = useRef<EditorView | null>(null);
  const onChangeRef = useRef(onChange);
  const onSaveRef = useRef(onSave);
  const latestValueRef = useRef(value);
  onChangeRef.current = onChange;
  onSaveRef.current = onSave;
  latestValueRef.current = value;

  useEffect(() => {
    if (!hostRef.current) return;
    const langExts = language === "python" ? [python()] : [];
    const state = EditorState.create({
      doc: latestValueRef.current,
      extensions: [
        basicSetup,
        ...langExts,
        keymap.of([
          {
            key: "Mod-s",
            run: () => {
              onSaveRef.current?.();
              return true;
            },
          },
        ]),
        EditorView.updateListener.of((u) => {
          if (u.docChanged) {
            onChangeRef.current(u.state.doc.toString());
          }
        }),
      ],
    });
    const view = new EditorView({ state, parent: hostRef.current });
    viewRef.current = view;
    return () => {
      view.destroy();
      viewRef.current = null;
    };
  }, [language]);

  useEffect(() => {
    const view = viewRef.current;
    if (!view) return;
    const cur = view.state.doc.toString();
    if (cur !== value) {
      view.dispatch({
        changes: { from: 0, to: cur.length, insert: value },
      });
    }
  }, [value]);

  return (
    <div
      ref={hostRef}
      style={{ height }}
      className="w-full overflow-hidden rounded-lg border border-zinc-200 bg-white"
    />
  );
}
