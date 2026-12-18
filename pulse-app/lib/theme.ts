export const Colors = {
  // Light desk. Green is money that is healthy. Blue is an action. Amber is something to look at.
  teal: '#0F6E56',
  tealDeep: '#0C5C48',
  tealSoft: '#E7F6F1',
  tealMid: '#1F8A6E',

  orange: '#B45309',
  orangeSoft: '#FFF6E8',
  orangeDeep: '#9A4408',

  green: '#0F6E56',
  greenSoft: '#E7F6F1',
  greenDeep: '#0C5C48',

  purple: '#3730A3',
  purpleSoft: '#EEF2FF',
  purpleDeep: '#312E81',

  blue: '#093DE6',
  blueSoft: '#E8EEFF',

  navy: '#0F172A',
  navyMid: '#64748B',
  navySoft: '#E8EEF5',

  cream: '#F1F5F9',
  white: '#FFFFFF',
  ink: '#0F172A',
  muted: '#64748B',
  mutedLight: '#94A3B8',
  border: '#E2E8F0',

  success: '#0F6E56',
  danger: '#B91C1C',
  warning: '#B45309',
  gold: '#A16207',
  goldSoft: '#FBF6E8',
} as const;

export const Fonts = {
  regular: 'Manrope_400Regular',
  medium: 'Manrope_500Medium',
  semibold: 'Manrope_600SemiBold',
  bold: 'Manrope_700Bold',
  extrabold: 'Manrope_800ExtraBold',
} as const;

export type MetricAccent = 'teal' | 'orange' | 'green' | 'purple' | 'blue';

export const MetricAccents: Record<
  MetricAccent,
  { main: string; soft: string; deep: string; border: string }
> = {
  teal: { main: Colors.teal, soft: Colors.tealSoft, deep: Colors.tealDeep, border: '#C9E8DE' },
  orange: { main: Colors.orange, soft: Colors.orangeSoft, deep: Colors.orangeDeep, border: '#F3D7B0' },
  green: { main: Colors.green, soft: Colors.greenSoft, deep: Colors.greenDeep, border: '#C9E8DE' },
  purple: { main: Colors.purple, soft: Colors.purpleSoft, deep: Colors.purpleDeep, border: '#D9E0FF' },
  blue: { main: Colors.blue, soft: Colors.blueSoft, deep: Colors.blue, border: '#D4DFFE' },
};
