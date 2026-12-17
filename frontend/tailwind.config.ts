import type { Config } from 'tailwindcss'
import defaultColors from 'tailwindcss/colors'

/**
 * Pretzel design tokens.
 *
 * One cohesive dark palette for the whole dashboard. Pages were written with
 * stock Tailwind hues (slate, emerald, violet, sky, ...), so instead of
 * rewriting ~1,500 class names we remap those families onto the palette.
 * `bg-slate-900` now means "card surface", `text-violet-400` means "iris
 * accent", and so on. New code should prefer the semantic names below
 * (`ink`, `brand`, `accent`, `iris`, `success`, `danger`, `coral`).
 *
 *   ink      cool blue-grey neutrals (from brand indigo #141B41)
 *   brand    teal (#177E89)   primary actions, links, agent ops
 *   accent   pollen (#FFC857) highlights, active nav, warnings
 *   coral    (#FC814A)        secondary accent, Pretzel.io marks
 *   iris     periwinkle       info, AI/insight surfaces
 *   success  emerald          healthy, positive trends
 *   danger   rose             errors, negative trends
 *
 * Text contrast (on ink-900 card surface): ink-300 9:1, ink-400 6.7:1,
 * ink-500 4.7:1. Keep body text at ink-400 or lighter.
 */
const ink = {
  50: '#F4F6FA',
  100: '#E7EBF3',
  200: '#CDD4E1',
  300: '#B8C0D0',
  400: '#9AA4B8',
  500: '#7C88A0',
  600: '#515C74',
  700: '#374159',
  800: '#252D42',
  900: '#171D2E',
  950: '#0E1322',
}

const brand = {
  50: '#ECFBFC',
  100: '#CFF4F6',
  200: '#A3E8EC',
  300: '#67D3DB',
  400: '#34BAC4',
  500: '#1E9DA8',
  600: '#177E89',
  700: '#15656F',
  800: '#154F58',
  900: '#13424A',
  950: '#082A31',
}

const accent = {
  50: '#FFF9EB',
  100: '#FFEFC7',
  200: '#FFE08F',
  300: '#FFD266',
  400: '#FFC857',
  500: '#F5A524',
  600: '#D9820F',
  700: '#B4600C',
  800: '#924A10',
  900: '#783D11',
  950: '#451F04',
}

const coral = {
  50: '#FFF4EE',
  100: '#FFE5D6',
  200: '#FECBAD',
  300: '#FDA97A',
  400: '#FC814A',
  500: '#F86425',
  600: '#E04A14',
  700: '#B93913',
  800: '#933017',
  900: '#772A16',
  950: '#401209',
}

const iris = {
  50: '#F0F1FE',
  100: '#E2E4FD',
  200: '#C9CCFB',
  300: '#A7ACF7',
  400: '#8B90F1',
  500: '#6F72E8',
  600: '#5A57DB',
  700: '#4A46BF',
  800: '#3D3A9A',
  900: '#35347A',
  950: '#1F1E47',
}

const success = defaultColors.emerald
const danger = defaultColors.rose

const config: Config = {
  content: [
    './pages/**/*.{js,ts,jsx,tsx,mdx}',
    './components/**/*.{js,ts,jsx,tsx,mdx}',
    './app/**/*.{js,ts,jsx,tsx,mdx}',
  ],
  theme: {
    extend: {
      colors: {
        // Semantic palette
        ink,
        brand,
        accent,
        coral,
        iris,
        success,
        danger,

        // Stock hue families folded into the palette
        slate: ink,
        gray: ink,
        zinc: ink,
        neutral: ink,
        stone: ink,
        teal: brand,
        cyan: brand,
        sky: brand,
        amber: accent,
        yellow: accent,
        orange: coral,
        blue: iris,
        indigo: iris,
        violet: iris,
        purple: iris,
        green: success,
        emerald: success,
        lime: success,
        red: danger,
        rose: danger,
        pink: danger,
        fuchsia: danger,

        // Legacy brand names, kept so existing classes still resolve
        pretzel: {
          ...accent,
          walnut: ink[900],
          teal: brand[600],
          pollen: accent[400],
          coral: coral[400],
          indigo: ink[900],
          tan: ink[300],
          'tan-light': ink[200],
          'tan-dark': ink[400],
        },
      },
      fontFamily: {
        sans: ['Inter', 'ui-sans-serif', 'system-ui', 'sans-serif'],
      },
    },
  },
  plugins: [],
}
export default config
