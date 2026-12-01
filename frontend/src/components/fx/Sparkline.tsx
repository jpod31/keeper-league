import { useInView } from './useInView'

/** A small line in a club colour that draws itself once on screen. */
export function Sparkline({ values, color, width = 120, height = 32, strokeWidth = 2.5, min, max, className }: {
  values: (number | null)[]; color: string; width?: number; height?: number; strokeWidth?: number; min?: number; max?: number; className?: string
}) {
  const [ref, seen] = useInView<SVGSVGElement>()
  const v = values.filter((x): x is number => x != null)
  if (v.length < 2) return null
  const lo = min ?? Math.min(...v), hi = max ?? Math.max(...v)
  const span = hi - lo || 1
  const pad = strokeWidth
  const pts = values.map((x, i) => x == null ? null : [pad + (i / (values.length - 1)) * (width - pad * 2), pad + (1 - (x - lo) / span) * (height - pad * 2)] as const)
    .filter((p): p is readonly [number, number] => !!p)
  const d = pts.map((p, i) => `${i ? 'L' : 'M'}${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(' ')
  const last = pts[pts.length - 1]
  return (
    <svg ref={ref} className={`fx-spark${seen ? ' on' : ''}${className ? ' ' + className : ''}`} width={width} height={height} viewBox={`0 0 ${width} ${height}`} aria-hidden="true">
      <path d={d} pathLength={1} fill="none" stroke={color} strokeWidth={strokeWidth} strokeLinecap="round" strokeLinejoin="round" />
      <circle cx={last[0]} cy={last[1]} r={strokeWidth + 1} fill={color} />
    </svg>
  )
}
