import { Pressable, Text, View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';

import { PulseTabIcon, type TabKey } from '@/components/pulse/PulseTabIcon';
import { usePulseScale } from '@/lib/responsive';
import { Colors, Fonts } from '@/lib/theme';

type Props = {
  state: { index: number; routes: Array<{ key: string; name: string }> };
  descriptors: Record<string, { options: any }>;
  emitter: {
    emit: (options: {
      type: 'tabPress';
      target?: string;
      canPreventDefault: true;
    }) => { defaultPrevented: boolean };
  };
  navigateToTab: (routeKey: string) => void;
};

const LABELS: Record<TabKey, string> = {
  today: 'Overview',
  work: 'Work',
  money: 'Finance',
  team: 'Team',
  insurance: 'Insurance',
};

function routeToTab(name: string): TabKey {
  if (name === 'index') return 'today';
  if (name === 'sales') return 'work';
  if (name === 'expenses') return 'money';
  if (name === 'staff') return 'team';
  if (name === 'insurance') return 'insurance';
  return 'today';
}

export function PulseTabBar({ state, descriptors, emitter, navigateToTab }: Props) {
  const insets = useSafeAreaInsets();
  const { fs } = usePulseScale();

  const visibleRoutes = state.routes.filter((route) => {
    const options = descriptors[route.key]?.options || {};
    return options.href !== null;
  });

  return (
    <View
      style={{
        paddingBottom: Math.max(insets.bottom, 8),
        paddingTop: 8,
        paddingHorizontal: 16,
        backgroundColor: Colors.canvas,
      }}
    >
      <View
        style={{
          flexDirection: 'row',
          backgroundColor: Colors.white,
          borderRadius: 28,
          padding: 6,
        }}
      >
        {visibleRoutes.map((route) => {
          const index = state.routes.findIndex((r) => r.key === route.key);
          const focused = state.index === index;
          const tab = routeToTab(route.name);
          const { options } = descriptors[route.key];
          const label = LABELS[tab] || options.title || route.name;
          const compact = visibleRoutes.length >= 5;

          const onPress = () => {
            const event = emitter.emit({
              type: 'tabPress',
              target: route.key,
              canPreventDefault: true,
            });
            if (!focused && !event.defaultPrevented) {
              navigateToTab(route.key);
            }
          };

          return (
            <Pressable
              key={route.key}
              onPress={onPress}
              accessibilityRole="button"
              accessibilityState={focused ? { selected: true } : {}}
              style={{
                flex: 1,
                alignItems: 'center',
                justifyContent: 'center',
                borderRadius: 18,
                minHeight: 48,
                paddingVertical: 8,
                paddingHorizontal: 2,
                backgroundColor: focused ? Colors.purpleSoft : 'transparent',
              }}
            >
              <View style={{ alignItems: 'center', gap: 3 }}>
                <PulseTabIcon name={tab} focused={focused} compact />
                <Text
                  numberOfLines={1}
                  style={{
                    fontFamily: Fonts.bold,
                    fontSize: fs(compact ? 10 : 11),
                    color: focused ? Colors.purple : Colors.muted,
                  }}
                >
                  {label}
                </Text>
              </View>
            </Pressable>
          );
        })}
      </View>
    </View>
  );
}
