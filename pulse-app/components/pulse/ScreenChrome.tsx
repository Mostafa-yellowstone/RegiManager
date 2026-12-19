import { Pressable, Text } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';

import { Colors, Fonts } from '@/lib/theme';

export function useScreenTop() {
  const insets = useSafeAreaInsets();
  return Math.max(insets.top, 20);
}

export function screenContent(top: number, bottom = 40) {
  return {
    paddingTop: top + 8,
    paddingHorizontal: 16,
    paddingBottom: bottom,
  } as const;
}

export function BackButton({ onPress }: { onPress: () => void }) {
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityLabel="Back"
      onPress={onPress}
      hitSlop={8}
      style={{
        alignSelf: 'flex-start',
        backgroundColor: Colors.purpleSoft,
        borderRadius: 999,
        paddingHorizontal: 12,
        minHeight: 36,
        justifyContent: 'center',
      }}
    >
      <Text style={{ fontFamily: Fonts.semibold, fontSize: 13, color: Colors.purple }}>{'‹  Back'}</Text>
    </Pressable>
  );
}
