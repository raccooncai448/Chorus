/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  theme: {
    extend: {
      fontFamily: {
        sans: ['Inter', 'ui-sans-serif', 'system-ui', '-apple-system', 'Segoe UI', 'Helvetica Neue', 'Arial', 'sans-serif'],
        mono: ['ui-monospace', 'SFMono-Regular', 'Menlo', 'Consolas', 'monospace'],
      },
      colors: {
        // The one accent. Red (tailwind `red`) is reserved for stale refusals and failures.
        accent: {
          50: '#eef1fd',
          100: '#dfe4fb',
          200: '#c3ccf7',
          300: '#9aa8f0',
          400: '#6f7fe8',
          500: '#4c5bdc',
          600: '#3b47c4',
          700: '#30399d',
        },
        ink: {
          50: '#f7f7f8',
          100: '#eeeef0',
          200: '#e0e0e4',
          300: '#c8c8cf',
          400: '#9c9ca6',
          500: '#71717c',
          600: '#52525c',
          700: '#3b3b44',
          800: '#26262d',
          900: '#17171c',
        },
      },
    },
  },
  plugins: [],
};
