import { useEffect, useRef, useState, type MouseEvent } from "react";
import { useTranslation } from "react-i18next";
import { getChartTheme } from "@/lib/chart-theme";
import { abbreviateNum, formatIstClock } from "@/lib/formatters";
import {
  bubbleRadius, colorStrength, fitPriceRange, scale, visibleWindow, type OrderFlowData,
} from "@/lib/orderflow";

export interface OrderFlowView {
  windowS: number;
  intensity: number;
  gamma: number;
  minTrade: number;
  largeTrade: number;
  heatmap: boolean;
  bubbles: boolean;
  vwap: boolean;
  profile: boolean;
  walls: boolean;
  cvd: boolean;
}

const HEIGHT = 460;
const CVD_HEIGHT = 80;
const AXIS_W = 64;
const PROFILE_W = 90;
const TIME_H = 18;

type Point = { x: number; y: number } | null;

/** Size the canvas for the screen's pixel ratio; null where there is no 2D context. */
function prepare(canvas: HTMLCanvasElement, width: number, height: number) {
  const ctx = canvas.getContext("2d");
  if (!ctx) return null;
  const dpr = window.devicePixelRatio || 1;
  canvas.width = Math.round(width * dpr);
  canvas.height = Math.round(height * dpr);
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.font = "10px ui-monospace, monospace";
  return ctx;
}

function draw(ctx: CanvasRenderingContext2D, width: number, data: OrderFlowData, view: OrderFlowView, mouse: Point) {
  const snap = data.latest;
  const { start, end, columns } = visibleWindow(data.columns, view.windowS);
  const range = snap && fitPriceRange(columns, snap.tick_size);
  if (!snap || !range) return;
  const theme = getChartTheme();
  const [lo, hi] = range;
  const plotW = width - AXIS_W - (view.profile ? PROFILE_W : 0);
  const plotH = HEIGHT - TIME_H;
  const x = (t: number) => scale(t, start, end, 0, plotW);
  const y = (p: number) => scale(p, lo, hi, plotH, 0);
  const tickH = Math.max(1, (snap.tick_size / (hi - lo)) * plotH);
  const colW = Math.max(1, plotW / view.windowS);

  ctx.save();
  ctx.beginPath();
  ctx.rect(0, 0, width, plotH);
  ctx.clip();

  if (view.heatmap) {
    let max = 0;
    for (const c of columns) for (const side of [c.bids, c.asks]) for (const [, s] of side) if (s > max) max = s;
    for (const c of columns) {
      for (const [side, color] of [[c.bids, theme.infoColor], [c.asks, theme.warningColor]] as const) {
        ctx.fillStyle = color;
        for (const [p, s] of side) {
          ctx.globalAlpha = colorStrength(s, max, view.gamma, view.intensity);
          ctx.fillRect(x(c.t), y(p) - tickH / 2, colW + 0.5, tickH);
        }
      }
    }
    ctx.globalAlpha = 1;
  }

  const line = (key: "best_bid" | "best_ask" | "last" | "vwap", color: string, lineWidth: number) => {
    ctx.strokeStyle = color;
    ctx.lineWidth = lineWidth;
    ctx.beginPath();
    let down = false;
    for (const c of columns) {
      const v = c[key];
      if (v === null) { down = false; continue; }
      if (down) ctx.lineTo(x(c.t), y(v));
      else ctx.moveTo(x(c.t), y(v));
      ctx.lineTo(x(c.t + 1), y(v));
      down = true;
    }
    ctx.stroke();
  };
  line("best_bid", theme.upColor, 1);
  line("best_ask", theme.downColor, 1);
  line("last", theme.tooltipText, 1.5);
  if (view.vwap) line("vwap", theme.maColors[1], 1.5);

  if (view.bubbles) {
    const trades = data.trades.filter((tr) => tr.t >= start && tr.size >= view.minTrade);
    const max = trades.reduce((m, tr) => (tr.size > m ? tr.size : m), 0);
    ctx.lineWidth = 3;
    for (const tr of trades) {
      const color = tr.side === "buy" ? theme.upColor : theme.downColor;
      const r = bubbleRadius(tr.size, max);
      ctx.fillStyle = color;
      ctx.globalAlpha = 0.75;
      ctx.beginPath();
      ctx.arc(x(tr.t), y(tr.price), r, 0, 2 * Math.PI);
      ctx.fill();
      if (tr.size >= view.largeTrade) {
        ctx.strokeStyle = color;
        ctx.globalAlpha = 0.35;
        ctx.beginPath();
        ctx.arc(x(tr.t), y(tr.price), r + 3, 0, 2 * Math.PI);
        ctx.stroke();
      }
    }
    ctx.globalAlpha = 1;
  }

  if (view.walls) {
    ctx.strokeStyle = ctx.fillStyle = theme.tooltipText;
    ctx.lineWidth = 1;
    ctx.setLineDash([5, 4]);
    for (const wall of snap.walls) {
      ctx.beginPath();
      ctx.moveTo(0, y(wall.price));
      ctx.lineTo(plotW, y(wall.price));
      ctx.stroke();
      ctx.fillText(abbreviateNum(wall.size), 4, y(wall.price) - 3);
    }
    ctx.setLineDash([]);
  }

  if (view.profile) {
    const max = snap.profile.reduce((m, [, b, s]) => (b + s > m ? b + s : m), 0);
    for (const [p, b, s] of snap.profile) {
      const top = y(p) - tickH / 2;
      const h = Math.max(1, tickH - 1);
      if (p === snap.poc) {
        ctx.fillStyle = theme.warningColor;
        ctx.globalAlpha = 0.35;
        ctx.fillRect(plotW, top, PROFILE_W, h);
        ctx.globalAlpha = 1;
      }
      const bought = scale(b, 0, max, 0, PROFILE_W);
      ctx.fillStyle = theme.upColor;
      ctx.fillRect(plotW, top, bought, h);
      ctx.fillStyle = theme.downColor;
      ctx.fillRect(plotW + bought, top, scale(s, 0, max, 0, PROFILE_W), h);
    }
  }
  ctx.restore();

  ctx.fillStyle = theme.textColor;
  for (let i = 0; i <= 5; i += 1) {
    const p = scale(i, 0, 5, lo, hi);
    ctx.fillText(p.toFixed(2), width - AXIS_W + 6, Math.min(plotH - 2, Math.max(9, y(p) + 3)));
  }
  const step = view.windowS / 5;
  for (let t = Math.ceil(start / step) * step; t < end; t += step) {
    ctx.fillText(formatIstClock(t), Math.min(x(t), plotW - 50), HEIGHT - 5);
  }

  if (mouse && mouse.x <= plotW && mouse.y <= plotH) {
    ctx.strokeStyle = theme.textColor;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(mouse.x, 0);
    ctx.lineTo(mouse.x, plotH);
    ctx.moveTo(0, mouse.y);
    ctx.lineTo(width - AXIS_W, mouse.y);
    ctx.stroke();
    const label = `${formatIstClock(scale(mouse.x, 0, plotW, start, end))}  ${scale(mouse.y, plotH, 0, lo, hi).toFixed(2)}`;
    ctx.fillStyle = theme.tooltipBg;
    ctx.fillRect(4, 4, ctx.measureText(label).width + 12, 18);
    ctx.fillStyle = theme.tooltipText;
    ctx.fillText(label, 10, 16);
  }
}

function drawCvd(ctx: CanvasRenderingContext2D, width: number, data: OrderFlowData, view: OrderFlowView) {
  const { start, end, columns } = visibleWindow(data.columns, view.windowS);
  const theme = getChartTheme();
  const plotW = width - AXIS_W - (view.profile ? PROFILE_W : 0);
  const max = columns.reduce((m, c) => Math.max(m, Math.abs(c.cvd)), 0) || 1;
  const zero = CVD_HEIGHT / 2;
  const colW = Math.max(1, plotW / view.windowS);
  for (const c of columns) {
    const top = scale(c.cvd, -max, max, CVD_HEIGHT, 0);
    ctx.fillStyle = c.cvd >= 0 ? theme.upColor : theme.downColor;
    ctx.fillRect(scale(c.t, start, end, 0, plotW), Math.min(top, zero), colW + 0.5, Math.abs(top - zero));
  }
  ctx.fillStyle = theme.gridColor;
  ctx.fillRect(0, zero, plotW, 1);
  const last = columns.at(-1);
  if (last) {
    ctx.fillStyle = theme.textColor;
    ctx.fillText(abbreviateNum(last.cvd), width - AXIS_W + 6, zero + 3);
  }
}

/** The price/time picture and, under it on the same x axis, the CVD strip. */
export function OrderFlowChart({ data, view }: { data: OrderFlowData; view: OrderFlowView }) {
  const { t } = useTranslation();
  const box = useRef<HTMLDivElement>(null);
  const main = useRef<HTMLCanvasElement>(null);
  const strip = useRef<HTMLCanvasElement>(null);
  const [width, setWidth] = useState(800);
  const [mouse, setMouse] = useState<Point>(null);

  useEffect(() => {
    const el = box.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(([entry]) => setWidth(Math.max(320, entry.contentRect.width)));
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    const frame = requestAnimationFrame(() => {
      const ctx = main.current && prepare(main.current, width, HEIGHT);
      if (ctx) draw(ctx, width, data, view, mouse);
    });
    return () => cancelAnimationFrame(frame);
  }, [data, view, width, mouse]);

  useEffect(() => {
    const frame = requestAnimationFrame(() => {
      const ctx = strip.current && prepare(strip.current, width, CVD_HEIGHT);
      if (ctx) drawCvd(ctx, width, data, view);
    });
    return () => cancelAnimationFrame(frame);
  }, [data, view, width]);

  const move = (e: MouseEvent<HTMLCanvasElement>) => {
    const rect = e.currentTarget.getBoundingClientRect();
    setMouse({ x: e.clientX - rect.left, y: e.clientY - rect.top });
  };

  return (
    <div ref={box} className="min-w-0 overflow-hidden">
      <canvas ref={main} role="img" aria-label={t("orderFlow.chart")} style={{ width, height: HEIGHT }} className="block cursor-crosshair" onMouseMove={move} onMouseLeave={() => setMouse(null)} />
      {view.cvd && (
        <>
          <div className="mt-2 text-xs text-muted-foreground">{t("orderFlow.cvd")}</div>
          <canvas ref={strip} role="img" aria-label={t("orderFlow.cvd")} style={{ width, height: CVD_HEIGHT }} className="block" />
        </>
      )}
    </div>
  );
}
