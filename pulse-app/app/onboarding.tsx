import { useCallback, useRef, useState } from 'react';
import { FlatList, Pressable, Text, useWindowDimensions, View, type ListRenderItemInfo } from 'react-native';
import { useRouter } from 'expo-router';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import Svg, { Path } from 'react-native-svg';

import { hapticLight, hapticMedium } from '@/lib/haptics';
import { markOnboardingComplete } from '@/lib/onboarding';
import { Colors, Fonts } from '@/lib/theme';

const SLIDES = ['welcome', 'finance', 'team', 'work'] as const;

export default function OnboardingScreen() {
  const router = useRouter();
  const insets = useSafeAreaInsets();
  const { width } = useWindowDimensions();
  const listRef = useRef<FlatList<(typeof SLIDES)[number]>>(null);
  const [index, setIndex] = useState(0);

  const finish = useCallback(async () => {
    await hapticMedium();
    await markOnboardingComplete();
    router.replace('/login');
  }, [router]);

  const next = useCallback(async () => {
    await hapticLight();
    if (index >= SLIDES.length - 1) {
      await finish();
      return;
    }
    const nextIndex = index + 1;
    listRef.current?.scrollToIndex({ index: nextIndex, animated: true });
    setIndex(nextIndex);
  }, [finish, index]);

  const renderItem = useCallback(
    ({ item }: ListRenderItemInfo<(typeof SLIDES)[number]>) => (
      <View style={{ width, paddingHorizontal: 22 }}>
        {item === 'welcome' ? <WelcomeArt /> : null}
        {item === 'finance' ? <FinanceArt /> : null}
        {item === 'team' ? <TeamArt /> : null}
        {item === 'work' ? <WorkArt /> : null}
      </View>
    ),
    [width],
  );

  const slide = COPY[index];

  return (
    <View style={{ flex: 1, backgroundColor: Colors.canvas, paddingTop: insets.top + 8, paddingBottom: Math.max(16, insets.bottom + 8) }}>
      <View style={{ paddingHorizontal: 22, flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between' }}>
        <View style={{ flexDirection: 'row', alignItems: 'center', gap: 8 }}>
          <View style={{ width: 36, height: 36, borderRadius: 12, backgroundColor: Colors.purpleDeep, alignItems: 'center', justifyContent: 'center' }}>
            <Svg width={18} height={12} viewBox="0 0 18 12">
              <Path d="M1 8 H5 L7 2 L10 11 L12 6 H17" stroke="#C6F36A" strokeWidth={1.8} fill="none" strokeLinecap="round" strokeLinejoin="round" />
            </Svg>
          </View>
          <Text style={{ fontFamily: Fonts.bold, fontSize: 22, color: Colors.navy }}>pulse</Text>
        </View>
        <Pressable accessibilityRole="button" accessibilityLabel="Skip" onPress={() => void finish()} style={{ backgroundColor: Colors.white, borderRadius: 999, paddingHorizontal: 14, minHeight: 32, justifyContent: 'center' }}>
          <Text style={{ fontFamily: Fonts.semibold, fontSize: 13, color: Colors.navy }}>Skip</Text>
        </Pressable>
      </View>

      <FlatList
        ref={listRef}
        data={SLIDES}
        keyExtractor={(item) => item}
        renderItem={renderItem}
        horizontal
        pagingEnabled
        showsHorizontalScrollIndicator={false}
        bounces={false}
        style={{ flex: 1, marginTop: 18 }}
        onMomentumScrollEnd={(event) => {
          const nextIndex = Math.round(event.nativeEvent.contentOffset.x / Math.max(1, width));
          if (nextIndex >= 0 && nextIndex < SLIDES.length) setIndex(nextIndex);
        }}
        getItemLayout={(_, i) => ({ length: width, offset: width * i, index: i })}
      />

      <View style={{ paddingHorizontal: 22 }}>
        <View style={{ flexDirection: 'row', gap: 6, marginBottom: 16 }}>
          {SLIDES.map((id, i) => (
            <View key={id} style={{ width: i === index ? 22 : 6, height: 6, borderRadius: 99, backgroundColor: i === index ? Colors.purple : '#D9D4E6' }} />
          ))}
        </View>
        <Text style={{ fontFamily: Fonts.extrabold, fontSize: 32, lineHeight: 38, color: Colors.navy, letterSpacing: -0.7 }}>{slide.title}</Text>
        <Text style={{ marginTop: 10, fontFamily: Fonts.medium, fontSize: 15, lineHeight: 22, color: Colors.muted }}>{slide.body}</Text>
        <Pressable accessibilityRole="button" onPress={() => void next()} style={{ marginTop: 22, minHeight: 52, borderRadius: 16, backgroundColor: Colors.purple, alignItems: 'center', justifyContent: 'center' }}>
          <Text style={{ fontFamily: Fonts.semibold, fontSize: 16, color: Colors.white }}>{index === SLIDES.length - 1 ? 'Get started' : 'Continue'}</Text>
        </Pressable>
      </View>
    </View>
  );
}

const COPY = [
  {
    title: 'Your business. In focus.',
    body: 'Everything important about your office, from one clear view.',
  },
  {
    title: 'Know what you actually earned.',
    body: 'Keep operating profit, bank income and bank expenses separate. Understand the difference in seconds.',
  },
  {
    title: 'Stay in tune with your team.',
    body: 'See who is on duty, who’s late, and the work your team contributes to the business.',
  },
  {
    title: 'Stay informed. Stay in control.',
    body: 'Review work, expenses and important alerts. When action is needed, open the matching record in RegiManager.',
  },
];

function WelcomeArt() {
  return (
    <View>
      <View style={{ backgroundColor: Colors.hero, borderRadius: 22, padding: 16 }}>
        <View style={{ flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center' }}>
          <Text style={{ fontFamily: Fonts.medium, fontSize: 13, color: '#D9D4EA' }}>Operating profit</Text>
          <Pill text="↑ 18.4%" />
        </View>
        <Text style={{ marginTop: 8, fontFamily: Fonts.extrabold, fontSize: 34, color: Colors.white }}>$3,740.00</Text>
        <Text style={{ marginTop: 4, fontFamily: Fonts.medium, fontSize: 12, color: '#C9C3DC' }}>Today’s performance</Text>
        <View style={{ marginTop: 12, flexDirection: 'row' }}>
          <Mini label="DMV processing" value="$2,180" />
          <Mini label="Insurance profit" value="$1,560" />
        </View>
      </View>
      <View style={{ marginTop: 10, flexDirection: 'row', gap: 10 }}>
        <Stat label="Records" value="49" hint="Today" />
        <Stat label="Policies bound" value="9" hint="Today" />
      </View>
    </View>
  );
}

function FinanceArt() {
  return (
    <View>
      <View style={{ backgroundColor: Colors.hero, borderRadius: 22, padding: 16 }}>
        <View style={{ flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center' }}>
          <Text style={{ fontFamily: Fonts.medium, fontSize: 13, color: '#D9D4EA' }}>Net bank cash flow</Text>
          <Pill text="↑ 8.2%" />
        </View>
        <Text style={{ marginTop: 8, fontFamily: Fonts.extrabold, fontSize: 34, color: Colors.white }}>$1,640.00</Text>
        <Text style={{ marginTop: 6, fontFamily: Fonts.medium, fontSize: 12, color: '#C9C3DC' }}>Bank income less bank expenses</Text>
      </View>
      <View style={{ marginTop: 10, backgroundColor: Colors.white, borderRadius: 22, padding: 16, gap: 14 }}>
        <Flow label="Money in" value="$4,860" color={Colors.purple} width="78%" />
        <Flow label="Money out" value="$3,220" color="#C4B6F8" width="52%" />
      </View>
    </View>
  );
}

function TeamArt() {
  return (
    <View>
      <View style={{ backgroundColor: Colors.hero, borderRadius: 22, padding: 16 }}>
        <Text style={{ fontFamily: Fonts.medium, fontSize: 13, color: '#D9D4EA' }}>Today’s attendance</Text>
        <View style={{ marginTop: 12, flexDirection: 'row' }}>
          <Mini label="On duty" value="12" light />
          <Mini label="Late" value="3" light valueColor="#E7C27A" />
          <Mini label="Still out" value="2" light />
        </View>
      </View>
      <View style={{ marginTop: 10, backgroundColor: Colors.white, borderRadius: 22, paddingHorizontal: 14 }}>
        <Person initials="AM" name="Alex M." status="On time" late={false} />
        <Person initials="JL" name="Jordan L." status="Late" late />
      </View>
    </View>
  );
}

function WorkArt() {
  return (
    <View>
      <View style={{ backgroundColor: Colors.white, borderRadius: 22, paddingHorizontal: 16, paddingTop: 14 }}>
        <Text style={{ fontFamily: Fonts.extrabold, fontSize: 16, color: Colors.navy }}>Needs attention</Text>
        <Attention title="Title transfer" meta="DMV · Waiting" value="$145" />
        <Attention title="Office supplies" meta="Expense · Over limit" value="-$245" />
        <Attention title="Personal auto policy" meta="Insurance · Bound" value="$260" />
      </View>
      <View style={{ marginTop: 10, backgroundColor: Colors.hero, borderRadius: 22, padding: 16 }}>
        <Text style={{ fontFamily: Fonts.bold, fontSize: 16, color: Colors.white }}>Read-only by design</Text>
        <Text style={{ marginTop: 4, fontFamily: Fonts.medium, fontSize: 13, lineHeight: 18, color: '#D9D4EA' }}>
          Your business data is never edited from Pulse.
        </Text>
      </View>
    </View>
  );
}

function Pill({ text }: { text: string }) {
  return (
    <View style={{ backgroundColor: Colors.greenSoft, borderRadius: 999, paddingHorizontal: 8, paddingVertical: 4 }}>
      <Text style={{ fontFamily: Fonts.bold, fontSize: 12, color: Colors.greenDeep }}>{text}</Text>
    </View>
  );
}

function Mini({ label, value, light, valueColor }: { label: string; value: string; light?: boolean; valueColor?: string }) {
  return (
    <View style={{ flex: 1 }}>
      <Text style={{ fontFamily: Fonts.medium, fontSize: 12, color: light ? '#C9C3DC' : '#C9C3DC' }}>{label}</Text>
      <Text style={{ marginTop: 2, fontFamily: Fonts.bold, fontSize: 18, color: valueColor || Colors.white }}>{value}</Text>
    </View>
  );
}

function Stat({ label, value, hint }: { label: string; value: string; hint: string }) {
  return (
    <View style={{ flex: 1, backgroundColor: Colors.white, borderRadius: 18, padding: 14 }}>
      <Text style={{ fontFamily: Fonts.medium, fontSize: 13, color: Colors.muted }}>{label}</Text>
      <Text style={{ marginTop: 6, fontFamily: Fonts.extrabold, fontSize: 26, color: Colors.navy }}>{value}</Text>
      <Text style={{ marginTop: 2, fontFamily: Fonts.medium, fontSize: 12, color: Colors.muted }}>{hint}</Text>
    </View>
  );
}

function Flow({ label, value, color, width }: { label: string; value: string; color: string; width: `${number}%` }) {
  return (
    <View>
      <View style={{ flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center' }}>
        <View style={{ flexDirection: 'row', alignItems: 'center', gap: 8 }}>
          <View style={{ width: 8, height: 8, borderRadius: 4, backgroundColor: color }} />
          <Text style={{ fontFamily: Fonts.medium, fontSize: 14, color: Colors.navy }}>{label}</Text>
        </View>
        <Text style={{ fontFamily: Fonts.bold, fontSize: 14, color: Colors.navy }}>{value}</Text>
      </View>
      <View style={{ marginTop: 8, height: 6, borderRadius: 99, backgroundColor: '#EEEAF6' }}>
        <View style={{ width, height: 6, borderRadius: 99, backgroundColor: color }} />
      </View>
    </View>
  );
}

function Person({ initials, name, status, late }: { initials: string; name: string; status: string; late: boolean }) {
  return (
    <View style={{ flexDirection: 'row', alignItems: 'center', gap: 10, paddingVertical: 12, borderTopWidth: late ? 1 : 0, borderTopColor: Colors.border }}>
      <View style={{ width: 32, height: 32, borderRadius: 16, backgroundColor: Colors.purpleSoft, alignItems: 'center', justifyContent: 'center' }}>
        <Text style={{ fontFamily: Fonts.bold, fontSize: 11, color: Colors.purple }}>{initials}</Text>
      </View>
      <Text style={{ flex: 1, fontFamily: Fonts.semibold, fontSize: 15, color: Colors.navy }}>{name}</Text>
      <View style={{ backgroundColor: late ? Colors.orangeSoft : Colors.greenSoft, borderRadius: 999, paddingHorizontal: 8, paddingVertical: 4 }}>
        <Text style={{ fontFamily: Fonts.semibold, fontSize: 12, color: late ? Colors.orangeDeep : Colors.greenDeep }}>{status}</Text>
      </View>
    </View>
  );
}

function Attention({ title, meta, value }: { title: string; meta: string; value: string }) {
  return (
    <View style={{ flexDirection: 'row', alignItems: 'center', paddingVertical: 12, borderTopWidth: 1, borderTopColor: Colors.border }}>
      <View style={{ flex: 1 }}>
        <Text style={{ fontFamily: Fonts.semibold, fontSize: 15, color: Colors.navy }}>{title}</Text>
        <Text style={{ marginTop: 2, fontFamily: Fonts.medium, fontSize: 12, color: Colors.muted }}>{meta}</Text>
      </View>
      <Text style={{ fontFamily: Fonts.bold, fontSize: 14, color: Colors.navy }}>{value} ›</Text>
    </View>
  );
}
