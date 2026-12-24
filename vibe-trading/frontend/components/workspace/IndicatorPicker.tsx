import { useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import type { IndicatorCatalogueEntry } from "@/lib/api";

export function IndicatorPicker({
  catalogue,
  active,
  onAdd,
  onRemove,
}: {
  catalogue: IndicatorCatalogueEntry[];
  active: { instanceId: string; name: string }[];
  onAdd(id: string): void;
  onRemove(instanceId: string): void;
}) {
  const { t } = useTranslation();
  const search = useRef<HTMLInputElement>(null);
  const [query, setQuery] = useState("");
  const wanted = query.trim().toLowerCase();
  const found = catalogue.filter(({ name }) => name.toLowerCase().includes(wanted));

  return (
    <div className="flex max-h-96 flex-col gap-2 text-sm">
      {active.length > 0 && (
        <ul className="flex flex-wrap gap-1">
          {active.map(({ instanceId, name }) => (
            <li key={instanceId} className="flex items-center gap-1 rounded-md border px-2 py-0.5">
              {name}
              <button
                type="button"
                aria-label={t("workspace.removeIndicator", { name })}
                className="px-1 text-muted-foreground hover:text-foreground"
                onClick={() => {
                  onRemove(instanceId);
                  // This button goes with its row: keep the keyboard inside the picker.
                  search.current?.focus();
                }}
              >
                ×
              </button>
            </li>
          ))}
        </ul>
      )}
      <input
        ref={search}
        type="search"
        autoFocus
        value={query}
        onChange={(event) => setQuery(event.target.value)}
        aria-label={t("workspace.addIndicator")}
        placeholder={t("workspace.addIndicator")}
        className="rounded-md border bg-background px-2 py-1"
      />
      {found.length === 0 && <p role="status">{t("workspace.noIndicatorMatch")}</p>}
      <ul className="min-h-0 overflow-y-auto">
        {found.map(({ id, name }) => (
          <li key={id}>
            <button type="button" className="w-full rounded-md px-2 py-1 text-start hover:bg-muted" onClick={() => onAdd(id)}>
              {name}
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
}
