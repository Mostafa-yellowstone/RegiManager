export const Colors = {
  // Pulse 2.0. Canvas is cool gray, the hero is indigo, actions are purple.
  canvas: '#F3F1F8',
  cream: '#F3F1F8',
  white: '#FFFFFF',
  ink: '#1C1730',
  navy: '#1C1730',
  navyMid: '#6F6980',
  navySoft: '#E7E3F2',
  muted: '#8A8498',
  mutedLight: '#B7B2C4',
  border: '#E6E2EE',

  hero: '#2C2748',
  purple: '#6D5AE6',
  purpleSoft: '#E7E3FB',
  purpleDeep: '#2A2444',

  teal: '#6D5AE6',
  tealDeep: '#2A2444',
  tealSoft: '#E7E3FB',
  tealMid: '#7C6BF0',

  blue: '#6D5AE6',
  blueSoft: '#E7E3FB',

  green: '#1E8A4C',
  greenSoft: '#DDF6E4',
  greenDeep: '#146636',

  orange: '#C56A12',
  orangeSoft: '#FDECD8',
  orangeDeep: '#9A4E08',

  danger: '#D12B3A',
  dangerSoft: '#FDE8EA',
  success: '#1E8A4C',
  warning: '#C56A12',
  gold: '#C56A12',
  goldSoft: '#FDECD8',
} as const;

export const Fonts = {
  regular: 'DMSans_400Regular',
  medium: 'DMSans_500Medium',
  semibold: 'DMSans_600SemiBold',
  bold: 'DMSans_700Bold',
  extrabold: 'DMSans_800ExtraBold',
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
