import { createLibrary } from "@openuidev/react-lang";
import { Badge, Card, Col, Row, Slider, Table } from "./primitives";
import { BacktestSummaryWidget } from "./widgets/BacktestSummaryWidget";
import { CandlestickWidget } from "./widgets/CandlestickWidget";
import { GreeksWidget } from "./widgets/GreeksWidget";
import { OptionsChainWidget } from "./widgets/OptionsChainWidget";
import { OptionsPayoffWidget } from "./widgets/OptionsPayoffWidget";
import { VolSurfaceWidget } from "./widgets/VolSurfaceWidget";

export const tradexLibrary = createLibrary({
  root: "Col",
  components: [
    Col,
    Row,
    Card,
    Badge,
    Slider,
    Table,
    CandlestickWidget,
    OptionsPayoffWidget,
    GreeksWidget,
    OptionsChainWidget,
    VolSurfaceWidget,
    BacktestSummaryWidget,
  ],
});

export type TradexLibrary = typeof tradexLibrary;
