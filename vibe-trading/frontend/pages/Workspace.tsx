import { useTranslation } from "react-i18next";

export function Workspace() {
  const { t } = useTranslation();
  return (
    <div className="flex h-full min-h-0 flex-col">
      <section aria-label={t("workspace.regions.topBar")} className="min-h-10 border-b border-border/60" />
      <div className="flex min-h-0 flex-1">
        <section aria-label={t("workspace.regions.stockList")} className="w-64 shrink-0 border-e border-border/60" />
        <div className="flex min-w-0 flex-1 flex-col">
          <section aria-label={t("workspace.regions.header")} className="min-h-16 border-b border-border/60" />
          <section aria-label={t("workspace.regions.chart")} className="min-h-0 flex-1" />
        </div>
      </div>
    </div>
  );
}
