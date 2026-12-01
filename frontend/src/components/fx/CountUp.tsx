import { useEffect, useState } from 'react'
import { animate } from 'framer-motion'
import { useInView, reducedMotion } from './useInView'

/** Counts from 0 to `value` the first time it is seen, then follows changes. */
export function CountUp({ value, decimals = 0, duration = 1.1, className }: { value: number; decimals?: number; duration?: number; className?: string }) {
  const [ref, seen] = useInView<HTMLSpanElement>()
  const [shown, setShown] = useState(reducedMotion() ? value : 0)
  useEffect(() => {
    if (!seen) return
    if (reducedMotion()) { setShown(value); return }
    const c = animate(shown, value, { duration, ease: [0.16, 1, 0.3, 1], onUpdate: setShown })
    return c.stop
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [seen, value])
  return <span ref={ref} className={className}>{decimals ? shown.toFixed(decimals) : Math.round(shown).toLocaleString()}</span>
}
