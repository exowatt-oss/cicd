import { cn } from '@/lib/format'

/* The official Graft mark (graft-main/assets/graft-mark-{light,dark}.svg), same paths: the
 * body takes the text colour (`currentColor`, `text-fg` by default) and the leaf the
 * `--graft-leaf` token, so one component is right in both themes. The viewBox is cropped
 * to the glyph so it stays crisp and optically centred at 14–28 px. */
const BODY =
  'M 72.719,43.983 L 87.406,36.174 A 33.000,33.000 0 0 1 90.000,49.000 L 90.000,77.500 A 33.000,33.000 0 0 1 34.076,101.238 A 8.250,8.250 0 0 1 45.538,89.369 A 16.500,16.500 0 0 0 73.500,77.579 A 33.000,33.000 0 0 1 29.364,67.035 L 44.051,59.226 A 16.500,16.500 0 0 0 72.719,43.983 Z'
const LEAF =
  'M 26.594,61.826 A 33.000,33.000 0 0 1 57.000,16.000 C 74.000,16.000 88.500,16.200 98.213,20.574 Q 102.455,20.244 99.528,23.047 L 69.949,38.774 A 16.500,16.500 0 0 0 41.281,54.017 Z'

export function GraftMark({ size = 16, className, title }: { size?: number; className?: string; title?: string }) {
  return (
    <svg
      viewBox="16 12 92 100"
      width={size * 0.92}
      height={size}
      className={cn('inline-block shrink-0 text-fg', className)}
      role={title ? 'img' : undefined}
      aria-label={title}
      aria-hidden={title ? undefined : true}
      focusable="false"
    >
      {title && <title>{title}</title>}
      <path d={BODY} fill="currentColor" />
      <path d={LEAF} fill="var(--graft-leaf)" />
    </svg>
  )
}
