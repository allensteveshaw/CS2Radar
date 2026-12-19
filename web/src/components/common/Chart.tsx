import { useEffect, useRef } from 'react';
import * as echarts from 'echarts';
import type { EChartsOption } from 'echarts';

/** 轻量 ECharts 封装：自适应尺寸、销毁管理；不引入额外依赖。 */
export function Chart({ option, height = 260, ariaLabel, onZoom }: { option: EChartsOption; height?: number; ariaLabel?: string; onZoom?:(lo:number,hi:number)=>void }) {
  const zoom = useRef(onZoom);
  zoom.current = onZoom;
  const ref = useRef<HTMLDivElement | null>(null);
  const inst = useRef<echarts.ECharts | null>(null);
  useEffect(() => {
    if (!ref.current) return;
    const chart = echarts.init(ref.current, undefined, { renderer: 'canvas' });
    inst.current = chart;
    chart.on('datazoom', () => {
      const state = (chart.getOption().dataZoom as {start:number;end:number}[] | undefined)?.[0];
      if (state) zoom.current?.(state.start,state.end);
    });
    const ro = new ResizeObserver(() => chart.resize());
    ro.observe(ref.current);
    return () => {
      ro.disconnect();
      chart.dispose();
      inst.current = null;
    };
  }, []);
  useEffect(() => {
    inst.current?.setOption(option, { notMerge: true });
  }, [option]);
  return (
    <div
      ref={ref}
      role="img"
      aria-label={ariaLabel}
      style={{ width: '100%', height, minWidth: 0 }}
    />
  );
}

export const CHART_COLORS = {
  portfolio: '#4f9cf9',
  benchmark: '#e6a23c',
  up: '#f0564a',
  down: '#22b573',
  grid: '#212932',
  axis: '#6b7887',
  text: '#9aa7b6',
  tooltipBg: '#1b222b',
  tooltipBorder: '#2a333f',
};

export function baseTooltip(): EChartsOption['tooltip'] {
  return {
    trigger: 'axis',
    backgroundColor: CHART_COLORS.tooltipBg,
    borderColor: CHART_COLORS.tooltipBorder,
    textStyle: { color: '#e7ecf2', fontSize: 12 },
    axisPointer: { type: 'line', lineStyle: { color: '#3a4656' } },
  };
}
