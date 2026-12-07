import { Component, type ReactNode, useCallback, useState } from "react";
import { Renderer, type OpenUIError, type ParseResult } from "@openuidev/react-lang";
import { tradexLibrary } from "@/lib/openui/tradexLibrary";

interface OpenUiErrorBoundaryProps {
  code: string;
  onFailure: (message: string) => void;
  children: ReactNode;
}

interface OpenUiErrorBoundaryState {
  hasError: boolean;
}

class OpenUiErrorBoundary extends Component<OpenUiErrorBoundaryProps, OpenUiErrorBoundaryState> {
  state: OpenUiErrorBoundaryState = { hasError: false };

  static getDerivedStateFromError(): OpenUiErrorBoundaryState {
    return { hasError: true };
  }

  componentDidCatch(error: Error) {
    this.props.onFailure(error.message || "Render error");
  }

  componentDidUpdate(prevProps: OpenUiErrorBoundaryProps) {
    if (this.state.hasError && prevProps.code !== this.props.code) {
      this.setState({ hasError: false });
    }
  }

  render() {
    if (this.state.hasError) return null;
    return this.props.children;
  }
}

export interface OpenUiBlockProps {
  code: string;
  complete?: boolean;
}

export default function OpenUiBlock({ code, complete = true }: OpenUiBlockProps) {
  const [fatalErrors, setFatalErrors] = useState<string[]>([]);
  const [missingRoot, setMissingRoot] = useState(false);
  const [runtimeFailure, setRuntimeFailure] = useState<string | null>(null);

  const handleParseResult = useCallback((result: ParseResult | null) => {
    if (!result) {
      setMissingRoot(true);
      return;
    }
    setMissingRoot(!result.root && !result.rootExpression);
  }, []);

  const handleError = useCallback((errors: OpenUIError[]) => {
    const blocking = errors
      .filter((err) => err.severity !== "warning")
      .map((err) => err.message);
    setFatalErrors(blocking);
  }, []);

  const handleBoundaryFailure = useCallback((message: string) => {
    setRuntimeFailure(message);
  }, []);

  const shouldFallback =
    complete && (runtimeFailure !== null || fatalErrors.length > 0 || missingRoot);

  if (shouldFallback) {
    const reason = runtimeFailure ?? fatalErrors[0] ?? "Unable to render interactive trading view.";
    return (
      <div className="my-2 rounded-xl border border-border/60 bg-muted/30 p-3 text-xs text-muted-foreground">
        <div className="flex items-center justify-between gap-2">
          <span>Interactive chart block fell back to raw source ({reason})</span>
        </div>
        <details className="mt-2">
          <summary className="cursor-pointer select-none font-medium text-foreground/80">
            View OpenUI source
          </summary>
          <pre className="mt-2 overflow-x-auto rounded-lg bg-background/70 p-2.5 font-mono text-[11px] leading-relaxed text-foreground">
            {code}
          </pre>
        </details>
      </div>
    );
  }

  return (
    <div className="my-2 not-prose" data-openui-block>
      <OpenUiErrorBoundary code={code} onFailure={handleBoundaryFailure}>
        <Renderer
          response={code}
          library={tradexLibrary}
          isStreaming={!complete}
          onParseResult={handleParseResult}
          onError={handleError}
        />
      </OpenUiErrorBoundary>
    </div>
  );
}
