import type { Config } from 'tailwindcss'

/**
 * Pretzel design tokens.
 *
 * One dark theme for the whole dashboard: warm charcoal neutrals, pollen gold
 * as the primary accent, teal as the secondary accent, coral for alerts.
 *
 * `slate` is remapped to the warm neutral ramp on purpose: every page already
 * uses slate-* for text, borders and surfaces, so the whole app moves onto the
 * new palette from this one place. Use `slate-*` (or the semantic tokens
 * below) for neutrals, never raw hex.
 */
const neutral = {
  50: '#F8F6F3',
  100: '#F1EDE7',
  200: '#E2DCD3',
  300: '#C9C1B5',
  400: '#ABA295',
  500: '#8C8478',
  600: '#675F55',
  700: '#463F38',
  800: '#2F2A25',
  900: '#201C19',
  950: '#161311',
}

/** shadcn/ui tokens, backed by the CSS variables in app/globals.css. */
const token = (name: string) => `rgb(var(--${name}) / <alpha-value>)`

const config: Config = {
  darkMode: 'class',
  content: [
    './pages/**/*.{js,ts,jsx,tsx,mdx}',
    './components/**/*.{js,ts,jsx,tsx,mdx}',
    './app/**/*.{js,ts,jsx,tsx,mdx}',
  ],
  theme: {
    extend: {
      screens: {
        xs: '420px',
      },
      colors: {
        slate: neutral,
        gray: neutral,

        canvas: '#100E0C',
        surface: {
          DEFAULT: '#1A1714',
          raised: '#221E1A',
        },
        line: {
          DEFAULT: '#2F2A25',
          strong: '#463F38',
        },

        background: token('background'),
        foreground: token('foreground'),
        card: { DEFAULT: token('card'), foreground: token('card-foreground') },
        popover: { DEFAULT: token('popover'), foreground: token('popover-foreground') },
        primary: { DEFAULT: token('primary'), foreground: token('primary-foreground') },
        secondary: { DEFAULT: token('secondary'), foreground: token('secondary-foreground') },
        muted: { DEFAULT: token('muted'), foreground: token('muted-foreground') },
        accent: { DEFAULT: token('accent'), foreground: token('accent-foreground') },
        destructive: { DEFAULT: token('destructive'), foreground: token('destructive-foreground') },
        border: token('border'),
        input: token('input'),
        ring: token('ring'),

        pretzel: {
          50: '#fef9ee',
          100: '#fef0d3',
          200: '#fddea6',
          300: '#fcc869',
          400: '#fbbf24',
          500: '#f59e0b',
          600: '#d97706',
          700: '#b45309',
          800: '#92400e',
          900: '#78350f',
          950: '#451a03',
          // Brand accents
          pollen: '#FFC857',
          teal: '#177E89',
          'teal-light': '#3FB0BB',
          coral: '#FC814A',
          // Legacy names, now pointing at the neutral surfaces
          walnut: '#1A1714',
          indigo: '#1A1714',
          tan: '#C9C1B5',
          'tan-light': '#E2DCD3',
          'tan-dark': '#ABA295',
        },
      },
      borderColor: {
        DEFAULT: token('border'),
      },
      boxShadow: {
        card: '0 1px 2px rgb(0 0 0 / 0.3), 0 0 0 1px rgb(255 255 255 / 0.02) inset',
        xs: '0 1px 2px rgb(0 0 0 / 0.25)',
      },
      fontFamily: {
        sans: ['Inter', 'ui-sans-serif', 'system-ui', 'sans-serif'],
      },
    },
  },
  plugins: [],
}
export default config
