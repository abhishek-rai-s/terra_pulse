import { Component } from "react";
import type { ErrorInfo, ReactNode } from "react";

type Props = { children: ReactNode };
type State = { failed: boolean };

/** Keep a rendering fault in the results panel from taking down the map and controls. */
export default class AnalysisPanelBoundary extends Component<Props, State> {
  state: State = { failed: false };

  static getDerivedStateFromError(): State { return { failed: true }; }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error("TerraPulse results panel failed to render", error, info.componentStack);
  }

  render() {
    if (this.state.failed) return <section className="results analysis-panel-error" role="alert">
      <h3>Results panel could not be displayed</h3>
      <p>The map and analysis controls are still available. Retry the results panel or reload the page.</p>
      <button type="button" onClick={() => this.setState({ failed: false })}>Retry results panel</button>
    </section>;
    return this.props.children;
  }
}
