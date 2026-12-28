import { ArrowLeft } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Link, Outlet } from "react-router";
import { useDarkMode } from "@/hooks/useDarkMode";

/** A full-width page of its own: no sidebar, same theme, one link back to the app. */
export function StandaloneLayout() {
  const { t } = useTranslation();
  useDarkMode(); // applies the stored theme, as the main layout does
  return (
    <div className="flex h-screen flex-col bg-background text-foreground">
      <header className="flex h-12 shrink-0 items-center gap-3 border-b border-border/60 bg-card/80 px-4 backdrop-blur-sm sm:px-6">
        <Link to="/" className="flex items-center gap-1.5 text-sm font-medium text-muted-foreground hover:text-foreground">
          <ArrowLeft className="h-4 w-4" aria-hidden="true" />
          {t("layout.backToApp")}
        </Link>
      </header>
      <main id="main" className="min-h-0 flex-1 overflow-auto">
        <Outlet />
      </main>
    </div>
  );
}
