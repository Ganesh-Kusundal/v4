// HalfTrend (everget): ratcheting stepped line. trend 0 = up (blue),
// 1 = down (red). Line never retraces within a trend; on flip it continues
// from the previous value (no gap). ATR(100)/2 * chDev only draws the
// channel ribbon + arrow offsets, never the signals.
function halftrend(bars, amp = 2, chDev = 2) {
  const n = bars.length;
  const ATR_P = 100;
  const tr = new Float64Array(n);
  const atr = new Float64Array(n).fill(NaN);
  const highPrice = new Float64Array(n);
  const lowPrice = new Float64Array(n);
  const highma = new Float64Array(n).fill(NaN);
  const lowma = new Float64Array(n).fill(NaN);
  let trSum = 0;
  let hSum = 0, lSum = 0;
  for (let i = 0; i < n; i++) {
    const b = bars[i];
    const pc = i ? bars[i - 1].close : b.close;
    tr[i] = Math.max(b.high - b.low, Math.abs(b.high - pc), Math.abs(b.low - pc));
    if (i < ATR_P - 1) trSum += tr[i];
    else if (i === ATR_P - 1) { trSum += tr[i]; atr[i] = trSum / ATR_P; }
    else atr[i] = (atr[i - 1] * (ATR_P - 1) + tr[i]) / ATR_P;
    hSum += b.high; lSum += b.low;
    if (i >= amp) { hSum -= bars[i - amp].high; lSum -= bars[i - amp].low; }
    if (i >= amp - 1) { highma[i] = hSum / amp; lowma[i] = lSum / amp; }
    let hh = -Infinity, ll = Infinity;
    for (let j = Math.max(0, i - amp + 1); j <= i; j++) {
      if (bars[j].high > hh) hh = bars[j].high;
      if (bars[j].low < ll) ll = bars[j].low;
    }
    highPrice[i] = hh; lowPrice[i] = ll;
  }

  let trend = 0, nextTrend = 0;
  let maxLowPrice = bars[0].low, minHighPrice = bars[0].high;
  let upV = NaN, downV = NaN;
  const trendArr = new Int8Array(n);
  const line = [], hi = [], lo = [], signals = [];
  for (let i = 0; i < n; i++) {
    const b = bars[i];
    const prevLow = i ? bars[i - 1].low : b.low;
    const prevHigh = i ? bars[i - 1].high : b.high;
    const trend1 = i ? trendArr[i - 1] : NaN;
    const up1 = upV, down1 = downV;

    if (nextTrend === 1) {
      maxLowPrice = Math.max(lowPrice[i], maxLowPrice);
      if (Number.isFinite(highma[i]) && highma[i] < maxLowPrice && b.close < prevLow) {
        trend = 1; nextTrend = 0; minHighPrice = highPrice[i];
      }
    } else {
      minHighPrice = Math.min(highPrice[i], minHighPrice);
      if (Number.isFinite(lowma[i]) && lowma[i] > minHighPrice && b.close > prevHigh) {
        trend = 0; nextTrend = 1; maxLowPrice = lowPrice[i];
      }
    }

    const atr2 = Number.isFinite(atr[i]) ? atr[i] / 2 : NaN;
    const dev = chDev * atr2;
    let ht, atrHi = NaN, atrLo = NaN, arrowUp = NaN, arrowDown = NaN;
    if (trend === 0) {
      let up;
      if (Number.isFinite(trend1) && trend1 !== 0) {
        up = down1;  // na(down[1]) ? down : down[1] -> down[1] either way
        arrowUp = up - atr2;
      } else {
        up = Number.isNaN(up1) ? maxLowPrice : Math.max(maxLowPrice, up1);
      }
      atrHi = up + dev; atrLo = up - dev;
      ht = up; upV = up;
    } else {
      let down;
      if (Number.isFinite(trend1) && trend1 !== 1) {
        down = up1;
        arrowDown = down + atr2;
      } else {
        down = Number.isNaN(down1) ? minHighPrice : Math.min(minHighPrice, down1);
      }
      atrHi = down + dev; atrLo = down - dev;
      ht = down; downV = down;
    }
    trendArr[i] = trend;
    if (Number.isFinite(ht)) line.push({ time: b.time, value: ht, up: trend === 0 });
    if (Number.isFinite(atrHi)) hi.push({ time: b.time, value: atrHi });
    if (Number.isFinite(atrLo)) lo.push({ time: b.time, value: atrLo });
    if (Number.isFinite(arrowUp) && trend === 0 && trend1 === 1) {
      signals.push({ time: b.time, position: "belowBar", color: "#5B8CFF", shape: "arrowUp" });
    }
    if (Number.isFinite(arrowDown) && trend === 1 && trend1 === 0) {
      signals.push({ time: b.time, position: "aboveBar", color: "#FF5C6C", shape: "arrowDown" });
    }
  }
  return { line, hi, lo, signals };
}


// HalfTrend: one continuous stepped line (blue up / red down) plus the
// faint ATR channel ribbon, drawn as canvas primitives.
function htLinePrimitive(chart, series, ht) {
  const UP = "#5B8CFF", DN = "#FF5C6C";
  const ribbon = (pts, color) => {
    const ts = chart.timeScale();
    return pts.map((p) => {
      const x = ts.timeToCoordinate(p.time);
      const y = series.priceToCoordinate(p.value);
      return x === null || y === null ? null : { x, y };
    }).filter(Boolean);
  };
  return {
    updateAllViews() {},
    paneViews() {
      return [{
        zOrder: () => "top",
        renderer: () => ({
          draw(target) {
            target.useMediaCoordinateSpace(({ context: ctx }) => {
              ctx.save();
              ctx.lineWidth = 1;
              // ribbon first (under the line)
              for (const [pts, color] of [[ribbon(ht.hi, DN), DN], [ribbon(ht.lo, UP), UP]]) {
                if (!pts.length) continue;
                ctx.strokeStyle = color + "55";
                ctx.beginPath();
                ctx.moveTo(pts[0].x, pts[0].y);
                for (let i = 1; i < pts.length; i++) ctx.lineTo(pts[i].x, pts[i].y);
                ctx.stroke();
              }
              // stepped line: segment color = trend at its right end
              const ts = chart.timeScale();
              const pts = ht.line.map((p) => {
                const x = ts.timeToCoordinate(p.time);
                const y = series.priceToCoordinate(p.value);
                return x === null || y === null ? null : { x, y, up: p.up };
              });
              ctx.lineWidth = 1.5;
              ctx.lineJoin = "round";
              let open = false, cur = null;
              for (let i = 1; i < pts.length; i++) {
                const a = pts[i - 1], b = pts[i];
                if (!a || !b) { if (open) { ctx.stroke(); open = false; } continue; }
                const col = b.up ? UP : DN;
                if (!open || col !== cur) {
                  if (open) ctx.stroke();
                  ctx.beginPath();
                  ctx.strokeStyle = col;
                  ctx.moveTo(a.x, a.y);
                  open = true; cur = col;
                }
                ctx.lineTo(b.x, b.y);
              }
              if (open) ctx.stroke();
              ctx.restore();
            });
          },
        }),
      }];
    },
  };
}
