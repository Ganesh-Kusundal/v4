import { Monitor, Moon, Sun } from "lucide-react";
import { useTranslation } from "react-i18next";
import type { ThemeMode } from "@/hooks/useDarkMode";
import { cn } from "@/lib/utils";

interface ThemeToggleProps {
  dark: boolean;
  mode: ThemeMode;
  onToggle: () => void;
  onSetMode: (mode: ThemeMode) => void;
}

export function ThemeToggle({ dark, mode, onToggle, onSetMode }: ThemeToggleProps) {
  const { t } = useTranslation();
  const lightLabel = t("layout.light", { defaultValue: "Light" });
  const darkLabel = t("layout.dark", { defaultValue: "Dark" });
  const nextLabel = dark ? lightLabel : darkLabel;

  return (
    <div className="flex items-center gap-1.5">
      <button
        type="button"
        onClick={onToggle}
        data-testid="header-theme-toggle"
        aria-pressed={dark}
        aria-label={`Switch to ${nextLabel.toLowerCase()} mode`}
        title={`Switch to ${nextLabel.toLowerCase()} mode (currently ${mode === "system" ? `system · ${dark ? "dark" : "light"}` : mode})`}
        className="inline-flex items-center gap-1.5 rounded-md border border-border/70 bg-background px-2.5 py-1.5 text-xs font-medium text-foreground transition-colors hover:bg-muted/70 whitespace-nowrap shrink-0 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40"
      >
        {dark ? (
          <Moon className="h-3.5 w-3.5 text-primary shrink-0" aria-hidden="true" />
        ) : (
          <Sun className="h-3.5 w-3.5 text-warning shrink-0" aria-hidden="true" />
        )}
        <span>{dark ? darkLabel : lightLabel}</span>
      </button>

      <button
        type="button"
        onClick={() => onSetMode("system")}
        data-testid="header-theme-system"
        aria-pressed={mode === "system"}
        aria-label="Use system theme preference"
        title={mode === "system" ? "Following system appearance" : "Reset to system appearance"}
        className={cn(
          "inline-flex items-center justify-center rounded-md border p-1.5 text-xs transition-colors shrink-0 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40",
          mode === "system"
            ? "border-primary/40 bg-primary/10 text-primary"
            : "border-border/70 bg-background text-muted-foreground hover:bg-muted/70 hover:text-foreground",
        )}
      >
        <Monitor className="h-3.5 w-3.5" aria-hidden="true" />
      </button>
    </div>
  );
}
