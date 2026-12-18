/** @type {import('tailwindcss').Config} */
module.exports = {
  content: ['./app/**/*.{js,jsx,ts,tsx}', './components/**/*.{js,jsx,ts,tsx}'],
  presets: [require('nativewind/preset')],
  theme: {
    extend: {
      colors: {
        navy: {
          DEFAULT: '#0F172A',
          mid: '#64748B',
          soft: '#E8EEF5',
        },
        teal: {
          DEFAULT: '#0F6E56',
          deep: '#0C5C48',
          soft: '#E7F6F1',
        },
        gold: {
          DEFAULT: '#A16207',
          soft: '#FBF6E8',
        },
        cream: '#F1F5F9',
        ink: '#0F172A',
        muted: '#64748B',
        border: '#E2E8F0',
        success: '#0F6E56',
        danger: '#B91C1C',
        warning: '#B45309',
        orange: '#B45309',
        purple: '#3730A3',
        pulseBlue: '#093DE6',
        white: '#FFFFFF',
      },
      fontFamily: {
        sans: ['Manrope_500Medium'],
        medium: ['Manrope_500Medium'],
        semibold: ['Manrope_600SemiBold'],
        bold: ['Manrope_700Bold'],
        extrabold: ['Manrope_800ExtraBold'],
      },
      fontSize: {
        display: ['34px', { lineHeight: '40px', fontWeight: '800', letterSpacing: '-0.6px' }],
        title: ['20px', { lineHeight: '28px', fontWeight: '700' }],
        body: ['15px', { lineHeight: '22px', fontWeight: '400' }],
        caption: ['12px', { lineHeight: '16px', fontWeight: '600' }],
      },
      boxShadow: {
        card: '0 8px 24px rgba(11, 61, 58, 0.08)',
      },
    },
  },
  plugins: [],
};
