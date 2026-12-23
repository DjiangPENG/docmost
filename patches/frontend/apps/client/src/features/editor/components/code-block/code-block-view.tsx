import { NodeViewContent, NodeViewProps, NodeViewWrapper, useEditorState } from "@tiptap/react";
import { ActionIcon, Group, Select, Tooltip } from "@mantine/core";
import { CopyButton } from "@/components/common/copy-button";
import { useLayoutEffect, useMemo, useRef, useState } from "react";
import { IconCheck, IconCopy } from "@tabler/icons-react";
import classes from "./code-block.module.css";
import { Suspense } from "react";
import { useTranslation } from "react-i18next";
import { lazyWithPrefetch } from "@/lib/lazy-prefetch.ts";

const MermaidView = lazyWithPrefetch(
  () => import("@/features/editor/components/code-block/mermaid-view.tsx"),
);

function indentOf(line: string): number {
  return line.length - line.trimStart().length;
}

export default function CodeBlockView(props: NodeViewProps) {
  const { t } = useTranslation();
  const { node, updateAttributes, extension, editor, getPos } = props;
  const { language } = node.attrs;
  const [languageValue, setLanguageValue] = useState<string | null>(
    language || null,
  );
  const [isSelected, setIsSelected] = useState(false);
  const [collapsed, setCollapsed] = useState(false);
  const [wrap, setWrap] = useState(false);
  const [foldedLines, setFoldedLines] = useState<number[]>([]);
  const [height, setHeight] = useState<number | null>(
    node.attrs.height ? Number(node.attrs.height) : null,
  );
  const [name, setName] = useState<string>(node.attrs.name || "");
  const dragState = useRef<{ startY: number; startHeight: number } | null>(null);
  const isMermaid = language === "mermaid";
  const wasMermaid = useRef(isMermaid);
  const text = node.textContent || "";
  const lines = useMemo(() => text.split("\n"), [text]);

  useLayoutEffect(() => {
    if (!isMermaid) {
      wasMermaid.current = false;
      return;
    }
    const updateSelection = () => {
      const { state } = editor;
      const { from, to } = state.selection;
      const pos = getPos();
      const isNodeSelected =
        (from >= pos && from < pos + node.nodeSize) ||
        (to > pos && to <= pos + node.nodeSize);
      setIsSelected(isNodeSelected);
    };
    if (!wasMermaid.current) updateSelection();
    wasMermaid.current = true;
    editor.on("selectionUpdate", updateSelection);
    return () => {
      editor.off("selectionUpdate", updateSelection);
    };
  }, [editor, isMermaid, getPos(), node.nodeSize]);

  const isEditable = useEditorState({
    editor,
    selector: ({ editor }) => editor?.isEditable ?? false,
  });

  function changeLanguage(language: string) {
    setLanguageValue(language);
    updateAttributes({ language });
  }

  const hiddenLines = useMemo(() => {
    const hidden = new Set<number>();
    for (const foldStart of foldedLines) {
      if (foldStart < 0 || foldStart >= lines.length - 1) continue;
      const baseIndent = indentOf(lines[foldStart]);
      for (let i = foldStart + 1; i < lines.length; i += 1) {
        if (lines[i].trim() === "") continue;
        if (indentOf(lines[i]) > baseIndent) {
          hidden.add(i);
        } else {
          break;
        }
      }
    }
    return hidden;
  }, [foldedLines, lines]);

  const hasFolds = hiddenLines.size > 0;
  const toggleFold = (index: number) => {
    setFoldedLines((previous) =>
      previous.includes(index)
        ? previous.filter((item) => item !== index)
        : [...previous, index],
    );
  };

  const onResizeStart = (event: React.PointerEvent<HTMLDivElement>) => {
    if (!isEditable) return;
    event.preventDefault();
    dragState.current = {
      startY: event.clientY,
      startHeight: height ?? Math.min(event.currentTarget.parentElement?.querySelector("pre")?.clientHeight || 160, 480),
    };
    const onMove = (moveEvent: PointerEvent) => {
      if (!dragState.current) return;
      const next = Math.max(60, dragState.current.startHeight + moveEvent.clientY - dragState.current.startY);
      setHeight(Math.round(next));
    };
    const onUp = () => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
      if (dragState.current && height !== null) {
        updateAttributes({ height });
      }
      setHeight((current) => {
        if (current !== null) updateAttributes({ height: current });
        return current;
      });
      dragState.current = null;
    };
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
  };

  const previewLines = lines.filter((_, index) => !hiddenLines.has(index));

  return (
    <NodeViewWrapper className="codeBlock" data-collapsed={collapsed || undefined}>
      <Group
        justify="space-between"
        contentEditable={false}
        className={classes.menuGroup}
        wrap="nowrap"
      >
        <Group gap={6} wrap="nowrap" className={classes.toolbarLeft}>
          <Tooltip label={collapsed ? t("Expand") : t("Collapse")} withArrow>
            <ActionIcon
              variant="subtle"
              color="gray"
              size="sm"
              aria-label={collapsed ? t("Expand") : t("Collapse")}
              onClick={() => setCollapsed((value) => !value)}
            >
              {collapsed ? "▸" : "▾"}
            </ActionIcon>
          </Tooltip>
          {isEditable ? (
            <input
              className={classes.nameInput}
              value={name}
              placeholder={t("Code block name")}
              aria-label={t("Code block name")}
              onChange={(event) => setName(event.target.value)}
              onBlur={() => updateAttributes({ name: name || null })}
            />
          ) : (
            <span className={classes.nameLabel}>{name || t("Code")}</span>
          )}
        </Group>
        <Group gap={6} wrap="nowrap">
          {isEditable ? (
            <Select
              placeholder="auto"
              checkIconPosition="right"
              data={extension.options.lowlight.listLanguages().sort()}
              value={languageValue}
              onChange={changeLanguage}
              searchable
              style={{ maxWidth: "130px" }}
              classNames={{ input: classes.selectInput }}
              disabled={!isEditable}
              comboboxProps={{ keepMounted: false }}
            />
          ) : (
            <span className={classes.langBadge}>{languageValue || "text"}</span>
          )}
          <Tooltip label={t("Toggle line wrap")} withArrow>
            <ActionIcon
              variant={wrap ? "light" : "subtle"}
              color="gray"
              size="sm"
              aria-label={t("Toggle line wrap")}
              onClick={() => setWrap((value) => !value)}
            >
              ↵
            </ActionIcon>
          </Tooltip>
          <Tooltip label={hasFolds ? t("Unfold all") : t("Fold lines")} withArrow>
            <ActionIcon
              variant="subtle"
              color="gray"
              size="sm"
              aria-label={t("Fold lines")}
              onClick={() => setFoldedLines([])}
              disabled={!hasFolds}
            >
              ⤢
            </ActionIcon>
          </Tooltip>
          <CopyButton value={text} timeout={2000}>
            {({ copied, copy }) => (
              <Tooltip label={copied ? t("Copied") : t("Copy")} withArrow position="right">
                <ActionIcon
                  color={copied ? "teal" : "gray"}
                  variant="subtle"
                  onClick={copy}
                  aria-label={t("Copy")}
                >
                  {copied ? <IconCheck size={16} /> : <IconCopy size={16} />}
                </ActionIcon>
              </Tooltip>
            )}
          </CopyButton>
        </Group>
      </Group>

      {!collapsed && (
        <div
          className={classes.codeBody}
          data-wrap={wrap || undefined}
          style={height ? { maxHeight: `${height}px`, overflow: "auto" } : undefined}
        >
          <div className={classes.gutter} contentEditable={false} aria-hidden="true">
            {lines.map((line, index) => {
              const foldable =
                index < lines.length - 1 &&
                lines.slice(index + 1).some((next) => next.trim() !== "") &&
                lines[index + 1] !== undefined &&
                indentOf(lines[index + 1]) > indentOf(line);
              const hidden = hiddenLines.has(index);
              return (
                <div key={index} className={classes.gutterLine}>
                  <button
                    type="button"
                    className={classes.foldButton}
                    disabled={!foldable}
                    onClick={() => toggleFold(index)}
                    title={t("Fold line")}
                    tabIndex={-1}
                  >
                    {foldedLines.includes(index) ? "+" : foldable ? "−" : " "}
                  </button>
                  <span>{index + 1}</span>
                  {hidden && foldedLines.includes(index - 1) && (
                    <span className={classes.continuation} title={t("Folded continuation")}>
                      ↳
                    </span>
                  )}
                </div>
              );
            })}
          </div>
          {hasFolds ? (
            <pre
              className={classes.foldPreview}
              data-wrap={wrap || undefined}
            >
              <code>{previewLines.join("\n")}</code>
            </pre>
          ) : (
            <pre
              spellCheck="false"
              data-wrap={wrap || undefined}
              hidden={
                ((language === "mermaid" && !isEditable) ||
                  (language === "mermaid" && !isSelected)) &&
                text.length > 0
              }
            >
              {/* @ts-ignore */}
              <NodeViewContent as="code" className={`language-${language}`} />
            </pre>
          )}
        </div>
      )}

      {!collapsed && isEditable && (
        <div
          className={classes.resizeHandle}
          contentEditable={false}
          role="separator"
          aria-label={t("Resize code block")}
          onPointerDown={onResizeStart}
        />
      )}

      {!collapsed && language === "mermaid" && (
        <Suspense fallback={null}>
          <MermaidView props={props} />
        </Suspense>
      )}
    </NodeViewWrapper>
  );
}
