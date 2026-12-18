import { useTranslation } from "react-i18next";
import { diffFields, fieldText, type RuleSetDto } from "@/lib/brain";

const json = (rs: RuleSetDto) => JSON.stringify(rs, null, 2);

/** Two versions side by side: the fields that changed (and only those), then each version's raw JSON. */
export function RuleDiffView({ before, after }: { before: RuleSetDto | null; after: RuleSetDto }) {
  const { t } = useTranslation();
  const changed = before ? diffFields(before, after) : [];
  const shown = before ? [before, after] : [after];

  return (
    <div className="space-y-3 p-4 text-sm">
      {!before ? (
        <p className="text-muted-foreground">{t("brainLab.diff.pick")}</p>
      ) : changed.length === 0 ? (
        <p className="text-muted-foreground">{t("brainLab.diff.none")}</p>
      ) : (
        <table aria-label={t("brainLab.diff.changed")} className="w-full text-xs">
          <thead>
            <tr className="text-muted-foreground">
              <th scope="col" className="text-start font-medium">{t("brainLab.diff.field")}</th>
              <th scope="col" className="text-start font-medium">{`v${before.version}`}</th>
              <th scope="col" className="text-start font-medium">{`v${after.version}`}</th>
            </tr>
          </thead>
          <tbody>
            {changed.map((c) => (
              <tr key={c.field} className="bg-warning/10">
                <th scope="row" className="text-start font-mono font-normal">{c.field}</th>
                <td className="font-mono">{c.before === undefined ? "—" : fieldText(c.before)}</td>
                <td className="font-mono font-medium">{c.after === undefined ? "—" : fieldText(c.after)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <div className="grid gap-3 md:grid-cols-2">
        {shown.map((rs) => (
          <figure key={rs.version} className="min-w-0 space-y-1">
            <figcaption className="text-xs text-muted-foreground">{t("brainLab.diff.raw", { version: rs.version })}</figcaption>
            <pre className="max-h-80 overflow-auto rounded-md border bg-muted/30 p-2 text-[11px]">{json(rs)}</pre>
          </figure>
        ))}
      </div>
    </div>
  );
}
