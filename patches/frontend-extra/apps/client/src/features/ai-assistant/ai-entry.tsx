import { Tooltip } from "@mantine/core";
import { IconSparkles } from "@tabler/icons-react";
import { useTranslation } from "react-i18next";
import clsx from "clsx";
import classes from "./ai-entry.module.css";
import "@/features/ai-assistant/ai-i18n";

type AiAssistantEntryProps = {
  variant?: "header" | "icon" | "floating";
  className?: string;
  onOpen?: () => void;
};

export function dispatchAiAssistantToggle(): void {
  window.dispatchEvent(new Event("docmost-ai-toggle"));
}

export default function AiAssistantEntry({
  variant = "header",
  className,
  onOpen,
}: AiAssistantEntryProps) {
  const { t } = useTranslation("aiAssistant");
  const label = t("aiAssistant.entryLabel");
  const showLabel = variant === "header";

  const button = (
    <button
      type="button"
      className={clsx(classes.entry, className)}
      data-variant={variant}
      aria-label={label}
      onClick={onOpen ?? dispatchAiAssistantToggle}
    >
      <span className={classes.icon} aria-hidden="true">
        <IconSparkles size={17} stroke={2} />
      </span>
      {showLabel && <span className={classes.label}>{label}</span>}
    </button>
  );

  if (variant === "header") {
    return button;
  }

  return (
    <Tooltip label={label} openDelay={250} withArrow>
      {button}
    </Tooltip>
  );
}
