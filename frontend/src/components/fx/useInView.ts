import { useCallback, useEffect, useState } from 'react'

/** True once the element has been on screen (fires once). Reduced motion: true at once.
 *  Returns a callback ref, so it works for elements that mount after the first render. */
export function useInView<T extends Element>(margin = '0px') {
  const [node, setNode] = useState<T | null>(null)
  const [seen, setSeen] = useState(() => typeof window !== 'undefined' && !!window.matchMedia?.('(prefers-reduced-motion: reduce)').matches)
  useEffect(() => {
    if (seen || !node) return
    const io = new IntersectionObserver(es => { if (es.some(e => e.isIntersecting)) { setSeen(true); io.disconnect() } }, { rootMargin: margin })
    io.observe(node)
    return () => io.disconnect()
  }, [seen, node, margin])
  const ref = useCallback((el: T | null) => setNode(el), [])
  return [ref, seen] as const
}

export const reducedMotion = () => typeof window !== 'undefined' && !!window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
