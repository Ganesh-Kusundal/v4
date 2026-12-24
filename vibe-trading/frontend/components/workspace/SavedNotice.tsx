import { useSyncExternalStore } from "react";
import { useTranslation } from "react-i18next";
import type { SavedDocument } from "@/lib/workspace/savedDocument";

const BUTTON = "rounded-md border px-2 py-0.5";

type Choices = Pick<SavedDocument<unknown>, "snapshot" | "subscribe" | "loadTheirs" | "keepMine">;

export function SavedNotice({ document }: { document: Choices }) {
  const { t } = useTranslation();
  const { status } = useSyncExternalStore(document.subscribe, () => document.snapshot);
  if (status === "loading" || status === "ready") return null;
  return (
    <div role="status" className="flex flex-wrap items-center gap-2 text-sm">
      <span>{t(`workspace.${status}`)}</span>
      {status === "conflict" && (
        <>
          <button type="button" className={BUTTON} onClick={() => void document.loadTheirs()}>
            {t("workspace.loadTheirs")}
          </button>
          <button type="button" className={BUTTON} onClick={() => void document.keepMine()}>
            {t("workspace.keepMine")}
          </button>
        </>
      )}
      {status === "unreadable" && (
        <button type="button" className={BUTTON} onClick={() => void document.keepMine()}>
          {t("workspace.replaceIt")}
        </button>
      )}
    </div>
  );
}
