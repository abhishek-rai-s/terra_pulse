import { Line } from "recharts";

export function withThreeMonthAverage<T extends { month: string }>(
  rows: T[], value: (row: T) => number | null | undefined,
): Array<T & { moving_average: number | null }> {
  const monthIndex = (month: string) => {
    const match = /^(\d{4})-(0[1-9]|1[0-2])$/.exec(month);
    return match ? Number(match[1]) * 12 + Number(match[2]) - 1 : null;
  };
  return rows.map((row, index) => {
    const window = rows.slice(Math.max(0, index - 2), index + 1);
    const months = window.map(item => monthIndex(item.month));
    const values = window.map(value);
    const valid = window.length === 3 && months.every(month => month != null) &&
      months[1]! === months[0]! + 1 && months[2]! === months[1]! + 1 &&
      values.every((item): item is number => item != null && Number.isFinite(item));
    return { ...row, moving_average: valid ? (values[0]! + values[1]! + values[2]!) / 3 : null };
  });
}

export function MovingAverageLine() {
  return <>
    <Line dataKey="moving_average" name="3-month moving average" stroke="#fff" strokeWidth={3.5}
      dot={false} activeDot={false} connectNulls={false} isAnimationActive={false} legendType="none" tooltipType="none" />
    <Line dataKey="moving_average" name="3-month moving average" stroke="#222" strokeOpacity={0.75}
      strokeWidth={1.5} strokeDasharray="5 4" dot={false} activeDot={false} connectNulls={false}
      isAnimationActive={false} legendType="none" tooltipType="none" />
  </>;
}

export function MovingAverageLegend() {
  return <div className="moving-average-legend"><span aria-hidden="true" />3-month moving average (three consecutive available months)</div>;
}
