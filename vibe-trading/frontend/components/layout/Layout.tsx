import { useTranslation } from "react-i18next";
import { useCallback, useEffect, useRef, useState } from "react";
import { Link, Outlet, useLocation, useSearchParams } from "react-router";
import { Check, Moon, Sun, Plus, Trash2, Pencil, MessageSquare, ChevronsLeft, ChevronsRight, Loader2, X } from "lucide-react";
import { cn } from "@/lib/utils";
import { useDarkMode } from "@/hooks/useDarkMode";
import { safeGet, safeSet } from "@/lib/storage";
import { useAgentStore } from "@/stores/agent";
import { useSessionsStore } from "@/stores/sessions";
import { BrandMark } from "@/components/common/BrandMark";
import { ConnectionBanner } from "@/components/layout/ConnectionBanner";
import { toast } from "sonner";
import { SidebarNavigation } from "./SidebarNavigation";
import { PageHelp } from "./PageHelp";
import { ThemeToggle } from "./ThemeToggle";
import { isNavigationActive, NAVIGATION_GROUPS, type NavigationItem } from "./navigation";

// APP_VERSION is sourced from en.json (app.version key).

export function Layout() {
  const { t } = useTranslation();

  const { pathname } = useLocation();
  const [searchParams] = useSearchParams();
  const { dark, mode, toggle, setMode } = useDarkMode();
  const sessions = useSessionsStore(s => s.sessions);
  const sessionsPhase = useSessionsStore(s => s.phase);
  const sessionsError = useSessionsStore(s => s.error);
  const refreshSessions = useSessionsStore(s => s.refresh);
  const sessionsLoading = sessionsPhase !== "settled";
  const pendingSessionActions = useRef(new Set<string>());
  const sseStatus = useAgentStore(s => s.sseStatus);
  const sseRetryAttempt = useAgentStore(s => s.sseRetryAttempt);
  const [collapsed, setCollapsed] = useState(() => safeGet("qa-sidebar") === "collapsed");
  const [sessionsOpen, setSessionsOpen] = useState(false);
  const sessionsPanelRef = useRef<HTMLDivElement>(null);
  const sessionsTriggerRef = useRef<HTMLButtonElement>(null);

  const activeSessionId = searchParams.get("session");
  const streamingSessionId = useAgentStore(s => s.streamingSessionId);

  useEffect(() => {
    if (!sessionsOpen) return;
    const dismiss = (event: MouseEvent) => {
      if (!sessionsPanelRef.current?.contains(event.target as Node)
        && !sessionsTriggerRef.current?.contains(event.target as Node)) setSessionsOpen(false);
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setSessionsOpen(false);
        sessionsTriggerRef.current?.focus();
      }
    };
    document.addEventListener("mousedown", dismiss);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", dismiss);
      document.removeEventListener("keydown", onKey);
    };
  }, [sessionsOpen]);

  useEffect(() => {
    safeSet("qa-sidebar", collapsed ? "collapsed" : "expanded");
  }, [collapsed]);

  useEffect(() => {
    const syncSidebarPreference = (event: StorageEvent) => {
      if (event.key !== null && event.key !== "qa-sidebar") return;
      setCollapsed(safeGet("qa-sidebar") === "collapsed");
    };
    window.addEventListener("storage", syncSidebarPreference);
    return () => window.removeEventListener("storage", syncSidebarPreference);
  }, []);

  const loadSessions = useCallback(() => { void refreshSessions(); }, [refreshSessions]);

  const isAgentPage = pathname.startsWith("/agent");
  const previousRoute = useRef<{ isAgentPage: boolean; sessionId: string | null } | null>(null);
  useEffect(() => {
    const previous = previousRoute.current;
    previousRoute.current = { isAgentPage, sessionId: activeSessionId };
    // The initial list also covers a direct link to a session. Later route
    // changes fetch only for a different page or an unlisted session.
    if (previous?.isAgentPage !== isAgentPage || (
      activeSessionId && previous?.sessionId !== activeSessionId
      && !useSessionsStore.getState().has(activeSessionId)
    )) {
      loadSessions();
    }
  }, [isAgentPage, activeSessionId, loadSessions]);

  useEffect(() => {
    window.addEventListener("focus", loadSessions);
    return () => window.removeEventListener("focus", loadSessions);
  }, [loadSessions]);

  const [deleteTarget, setDeleteTarget] = useState<string | null>(null);
  const [renameTarget, setRenameTarget] = useState<string | null>(null);
  const [renameValue, setRenameValue] = useState("");

  const deleteSession = async (sid: string) => {
    if (pendingSessionActions.current.has(sid)) return;
    pendingSessionActions.current.add(sid);
    try {
      await useSessionsStore.getState().remove(sid);
      setDeleteTarget(null);
    } catch (error) {
      toast.error(error instanceof Error ? error.message : t("settings.unknownError"));
    } finally {
      pendingSessionActions.current.delete(sid);
    }
  };

  const renameSession = async (sid: string) => {
    if (!renameValue.trim()) { setRenameTarget(null); return; }
    if (pendingSessionActions.current.has(sid)) return;
    pendingSessionActions.current.add(sid);
    const title = renameValue.trim();
    try {
      await useSessionsStore.getState().rename(sid, title);
      setRenameTarget(null);
    } catch (error) {
      toast.error(error instanceof Error ? error.message : t("settings.unknownError"));
    } finally {
      pendingSessionActions.current.delete(sid);
    }
  };

  return (
    <div className="flex h-screen bg-background rtl:flex-row-reverse">
      <a
        href="#main"
        className="sr-only focus:not-sr-only focus:fixed focus:start-4 focus:top-4 focus:z-[70] focus:rounded-md focus:bg-background focus:px-4 focus:py-2 focus:text-sm focus:font-medium focus:text-foreground focus:shadow-lg focus:outline-none focus:ring-2 focus:ring-primary/40"
      >
        {t('layout.skipToMain', { defaultValue: 'Skip to main content' })}
      </a>
      {/* Sidebar */}
      <aside
        aria-label={t('layout.sidebar', { defaultValue: 'Vibe-Trading sidebar' })}
        className={cn(
          "max-md:w-12 border-e border-border/60 bg-card flex flex-col shrink-0 transition-all duration-200 overflow-visible",
          collapsed ? "w-12" : "w-64"
        )}
      >
        {/* Brand */}
        <div className={cn("border-b border-border/60", collapsed ? "p-2 flex justify-center" : "p-4 max-md:p-2 max-md:flex max-md:justify-center")}>
          <Link
            to="/"
            aria-label="Vibe-Trading"
            className={cn("flex items-center", collapsed ? "justify-center" : "gap-2 max-md:justify-center")}
          >
            <BrandMark className="h-6 w-6 shrink-0" />
            {!collapsed && (
              <span className="text-[15px] font-semibold tracking-tight max-md:hidden">Vibe-Trading</span>
            )}
          </Link>
        </div>

        {/* Nav */}
        <SidebarNavigation collapsed={collapsed} />

        <button
          ref={sessionsTriggerRef}
          type="button"
          aria-label={t("layout.sessions")}
          aria-expanded={sessionsOpen}
          aria-controls="sidebar-sessions"
          title={t("layout.sessions")}
          onClick={() => setSessionsOpen((open) => !open)}
          className={cn("mx-1 mt-2 flex items-center justify-center rounded-md border-t p-2 text-muted-foreground hover:bg-muted", !collapsed && "md:hidden")}
        >
          <MessageSquare className="h-4 w-4" />
        </button>

        {/* Compact layouts keep history and new-chat actions in a disclosure. */}
        {(!collapsed || sessionsOpen) && (
          <div
            ref={sessionsPanelRef}
            id="sidebar-sessions"
            aria-label={t("layout.sessions")}
            className={cn("overflow-auto flex flex-col border-border/60", sessionsOpen
              ? "fixed inset-y-0 start-12 z-40 w-[min(18rem,calc(100vw-3rem))] border-e bg-card shadow-xl"
              : "flex-1 border-t mt-2 max-md:hidden")}
          >
            <div className="flex items-center justify-between px-4 py-2">
              <span className="flex items-center gap-1.5 text-xs font-medium text-muted-foreground">
                <MessageSquare className="h-3.5 w-3.5" />
                {t('layout.sessions')}
              </span>
              <Link
                to="/agent"
                onClick={() => setSessionsOpen(false)}
                aria-label={t('layout.newChat')}
                className="flex items-center gap-1 p-1.5 text-xs text-muted-foreground hover:text-foreground transition-colors"
                title={t('layout.newChat')}
              >
                <Plus className="h-3.5 w-3.5" aria-hidden="true" />
              </Link>
              {sessionsOpen && <button type="button" aria-label={t("layout.collapse")} onClick={() => { setSessionsOpen(false); sessionsTriggerRef.current?.focus(); }} className="rounded p-1.5 text-muted-foreground hover:bg-muted"><X className="h-4 w-4" /></button>}
            </div>

            {sessionsOpen && sessionsError && (
              <div className="mx-3 mb-3 rounded-md border border-warning/30 bg-warning/10 p-3 text-xs">
                <p>{t("layout.sessionsLoadFailed")} {sessionsError}</p>
                <button type="button" onClick={loadSessions} disabled={sessionsLoading} className="mt-2 rounded border px-2 py-1 disabled:opacity-50">{t("connection.retry")}</button>
              </div>
            )}

            <div className="px-2 pb-2 space-y-0.5 overflow-auto flex-1">
              {sessionsPhase === "initial" ? (
                <div className="space-y-1.5 px-2 py-1">
                  {[1, 2, 3].map((i) => (
                    <div key={i} className="h-7 rounded-md bg-muted/50 animate-pulse" />
                  ))}
                </div>
              ) : !sessionsError && sessions.length === 0 ? (
                <p className="px-3 py-2 text-xs text-muted-foreground/60">{t('layout.noSessions')}</p>
              ) : null}
              {sessions.map((s) => {
                const isActive = s.session_id === activeSessionId;
                const isDeleting = deleteTarget === s.session_id;
                const isRenaming = renameTarget === s.session_id;
                return (
                  <div key={s.session_id} className="group relative flex items-center">
                    {isRenaming ? (
                      <input
                        autoFocus
                        value={renameValue}
                        onChange={(e) => setRenameValue(e.target.value)}
                        onKeyDown={(e) => { if (e.key === "Enter") renameSession(s.session_id); if (e.key === "Escape") setRenameTarget(null); }}
                        onBlur={() => renameSession(s.session_id)}
                        aria-label={`${t('layout.rename')}: ${s.title || s.session_id}`}
                        className="flex-1 min-w-0 ps-3 pe-2 py-1.5 rounded-md text-xs border border-primary bg-background outline-none focus:ring-2 focus:ring-primary/40"
                      />
                    ) : (
                      <Link
                        to={`/agent?session=${s.session_id}`}
                        onClick={() => setSessionsOpen(false)}
                        className={cn(
                          "flex-1 min-w-0 ps-3 pe-14 py-1.5 rounded-md text-xs transition-colors truncate block border-s-2",
                          isActive
                            ? "border-s-primary bg-primary/10 text-primary font-medium"
                            : "border-s-transparent text-muted-foreground hover:bg-muted hover:text-foreground"
                        )}
                        title={s.title || s.session_id}
                      >
                        <span className="flex min-w-0 items-center gap-1.5">
                          {streamingSessionId === s.session_id ? (
                            <Loader2 className="h-3 w-3 shrink-0 animate-spin text-primary" />
                          ) : (
                            // Transparent placeholder keeps titles aligned with
                            // spinner rows without a meaningless gray dot.
                            <span className={cn(
                              "h-1.5 w-1.5 rounded-full shrink-0",
                              isActive ? "bg-primary/70" : "bg-transparent"
                            )} />
                          )}
                          <span className="min-w-0 truncate">{s.title || s.session_id.slice(0, 16)}</span>
                        </span>
                      </Link>
                    )}
                    {!isRenaming && isDeleting ? (
                      <div className="absolute right-0.5 flex items-center gap-0.5">
                        <button onClick={() => deleteSession(s.session_id)} className="p-1.5 text-danger hover:bg-danger/10 rounded text-[10px] font-medium">{t('layout.confirm')}</button>
                        <button onClick={() => setDeleteTarget(null)} className="p-1.5 text-muted-foreground hover:bg-muted rounded text-[10px]">{t('layout.cancel')}</button>
                      </div>
                    ) : !isRenaming ? (
                      <div className="absolute right-1 opacity-0 group-hover:opacity-100 group-focus-within:opacity-100 flex items-center gap-0.5 transition-opacity">
                        <button
                          onClick={(e) => { e.preventDefault(); e.stopPropagation(); setRenameTarget(s.session_id); setRenameValue(s.title || ""); }}
                          className="p-1.5 text-muted-foreground hover:text-foreground rounded"
                          title={t('layout.rename')}
                        >
                          <Pencil className="h-3 w-3" />
                        </button>
                        <button
                          onClick={(e) => { e.preventDefault(); e.stopPropagation(); setDeleteTarget(s.session_id); }}
                          className="p-1.5 text-muted-foreground hover:text-danger rounded"
                          title={t('layout.delete')}
                        >
                          <Trash2 className="h-3 w-3" />
                        </button>
                      </div>
                    ) : null}
                  </div>
                );
              })}
            </div>
          </div>
        )}

        {/* Spacer when collapsed */}
        {collapsed && <div className="flex-1" />}

        {/* Footer */}
        <div className={cn("mt-auto border-t border-border/60", collapsed ? "p-1 flex flex-col items-center gap-1" : "p-3 space-y-2 max-md:p-1 max-md:flex max-md:flex-col max-md:items-center max-md:gap-1 max-md:space-y-0")}>
          {collapsed ? (
            <>
              <button onClick={toggle} className="p-1.5 text-muted-foreground hover:text-foreground rounded transition-colors" title={dark ? t('layout.light') : t('layout.dark')}>
                {dark ? <Sun className="h-3.5 w-3.5" /> : <Moon className="h-3.5 w-3.5" />}
              </button>
              <button onClick={() => setCollapsed(false)} className="p-1.5 text-muted-foreground hover:text-foreground rounded transition-colors" title={t('layout.expand')}>
                <ChevronsRight className="h-3.5 w-3.5" />
              </button>
            </>
          ) : (
            <>
              <div className="flex items-center justify-between max-md:flex-col">
                <button
                  onClick={toggle}
                  className="flex items-center gap-1.5 p-1.5 text-xs text-muted-foreground hover:text-foreground transition-colors"
                >
                  {dark ? <Sun className="h-3.5 w-3.5" /> : <Moon className="h-3.5 w-3.5" />}
                  <span className="max-md:hidden">{dark ? t('layout.light') : t('layout.dark')}</span>
                </button>
                <div className="flex items-center gap-1 max-md:hidden">
                  <button
                    onClick={() => setCollapsed(true)}
                    className="p-1.5 text-muted-foreground hover:text-foreground rounded transition-colors"
                    title={t('layout.collapse')}
                  >
                    <ChevronsLeft className="h-3.5 w-3.5" />
                  </button>
                </div>
              </div>
              <div className="flex flex-col gap-1 max-md:items-center">
                {/* About is marketing, not a work surface — it lives here by
                    the version stamp instead of in the primary nav. */}
                <div className="flex items-center gap-1.5 text-[10px] text-muted-foreground/60 max-md:hidden">
                  <span>{t('app.version')}</span>
                  <span aria-hidden="true">·</span>
                  <Link to="/about" className="transition-colors hover:text-foreground">
                    {t('layout.about')}
                  </Link>
                </div>
              </div>
            </>
          )}
        </div>
      </aside>

      {/* Main */}
      <div className="relative flex-1 flex flex-col overflow-hidden">
        {/* Main Header */}
        {(() => {
          const navItem = NAVIGATION_GROUPS.flatMap<NavigationItem>((g) => [...g.items]).find((entry) =>
            isNavigationActive(entry.to, pathname),
          );
          const NavIcon = navItem?.icon;
          const pageTitle = navItem
            ? navItem.id === "dashboard"
              ? t("layout.dashboard" as never, { defaultValue: "Market Overview" })
              : navItem.id === "backtestingLab"
                ? t("layout.backtestingLab" as never, { defaultValue: "Backtesting Lab" })
                : navItem.id === "intradayEdge"
                  ? t("layout.intradayEdge" as never, { defaultValue: "Intraday Edge" })
                  : t(`layout.${navItem.id}`)
            : pathname.startsWith("/runs/")
              ? t("runDetail.title" as never, { defaultValue: "Backtest Report" })
              : pathname === "/compare"
                ? t("compare.title" as never, { defaultValue: "Compare Runs" })
                : pathname === "/about"
                  ? t("layout.about", { defaultValue: "About" })
                  : "Vibe-Trading";
          return (
            <header className="flex h-12 shrink-0 items-center justify-between gap-3 border-b border-border/60 bg-card/80 px-4 backdrop-blur-sm sm:px-6">
              <div className="flex min-w-0 items-center gap-2 text-sm font-medium text-foreground">
                {NavIcon && <NavIcon className="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden="true" />}
                <span className="truncate">{pageTitle}</span>
              </div>
              <ThemeToggle dark={dark} mode={mode} onToggle={toggle} onSetMode={setMode} />
            </header>
          );
        })()}
        {sessionsError ? (
          <div role="alert" className="flex flex-wrap items-center gap-2 border-b border-warning/30 bg-warning/10 px-4 py-2 text-xs">
            <span className="font-medium">{t("layout.sessionsLoadFailed")}</span>
            <span className="text-muted-foreground">{sessionsError}</span>
            <button type="button" onClick={loadSessions} disabled={sessionsLoading} className="ms-auto rounded-md border px-2 py-1 disabled:opacity-50">
              {sessionsLoading ? t("settings.loading") : t("connection.retry")}
            </button>
            <Link to="/settings" className="text-primary underline">{t("layout.settings")}</Link>
          </div>
        ) : <ConnectionBanner status={sseStatus} retryAttempt={sseRetryAttempt} />}
        <main id="main" className="flex-1 min-h-0 overflow-auto">
          <PageHelp />
          <Outlet />
        </main>
      </div>
    </div>
  );
}
