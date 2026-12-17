/**
 * Pretzel design tokens for places Tailwind classes can't reach
 * (Recharts props, inline styles). Keep in sync with tailwind.config.ts.
 */
export const theme = {
  canvas: '#100E0C',
  surface: '#1A1714',
  raised: '#221E1A',
  line: '#2F2A25',
  lineStrong: '#463F38',
  text: '#F1EDE7',
  textSoft: '#E2DCD3',
  muted: '#ABA295',
  subtle: '#8C8478',
  gold: '#FFC857',
  teal: '#177E89',
  tealLight: '#3FB0BB',
  coral: '#FC814A',
} as const;

/** Categorical series colors, in order. Brand first, then distinct supporting hues. */
export const chartPalette = [
  theme.gold,
  theme.tealLight,
  theme.coral,
  '#A78BFA', // violet
  '#60A5FA', // blue
  '#34D399', // emerald
] as const;

/** Spread onto <XAxis>/<YAxis>. */
export const chartAxis = {
  stroke: theme.subtle,
  fontSize: 11,
  tickLine: false,
  axisLine: false,
} as const;

/** Spread onto <CartesianGrid>. */
export const chartGrid = {
  stroke: theme.line,
  strokeDasharray: '3 3',
} as const;

/** Spread onto <Tooltip>. */
export const chartTooltip = {
  contentStyle: {
    backgroundColor: theme.raised,
    border: `1px solid ${theme.lineStrong}`,
    borderRadius: 8,
    fontSize: 12,
    color: theme.text,
    boxShadow: '0 8px 24px rgb(0 0 0 / 0.4)',
  },
  itemStyle: { color: theme.textSoft },
  labelStyle: { color: theme.muted, marginBottom: 4 },
  cursor: { fill: 'rgb(255 255 255 / 0.04)', stroke: theme.lineStrong },
} as const;
