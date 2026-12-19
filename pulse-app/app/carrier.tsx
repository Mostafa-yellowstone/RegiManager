import { useLocalSearchParams, useRouter } from 'expo-router';
import { Pressable, ScrollView, Text, View } from 'react-native';

import { BackButton, screenContent, useScreenTop } from '@/components/pulse/ScreenChrome';
import { crmInsuranceUrl, openCrmUrl } from '@/lib/crmLinks';
import { formatMoney } from '@/lib/format';
import { hapticSelection } from '@/lib/haptics';
import { Colors, Fonts } from '@/lib/theme';

function param(value: string | string[] | undefined) {
  if (Array.isArray(value)) return value[0] || '';
  return value || '';
}

function money(value: string) {
  const amount = Number(value);
  return Number.isFinite(amount) ? formatMoney(amount) : '';
}

export default function CarrierScreen() {
  const router = useRouter();
  const top = useScreenTop();
  const params = useLocalSearchParams<{
    name?: string;
    binds?: string;
    active?: string;
    premium?: string;
    commission?: string;
    broker?: string;
    earned?: string;
    received?: string;
    unearned?: string;
    book?: string;
  }>();
  const binds = param(params.binds);
  const bookRows = [
    ['Active policies', param(params.active)],
    ['Book premium', money(param(params.book))],
    ['Earned commission', money(param(params.earned))],
    ['Received', money(param(params.received))],
    ['Unearned', money(param(params.unearned))],
  ].filter((row) => row[1]);

  return (
    <ScrollView style={{ flex: 1, backgroundColor: Colors.canvas }} contentContainerStyle={screenContent(top)}>
      <BackButton onPress={() => router.back()} />
      <Text style={{ marginTop: 16, fontFamily: Fonts.extrabold, fontSize: 32, color: Colors.navy, letterSpacing: -0.6 }}>
        {param(params.name) || 'Carrier'}
      </Text>
      <Text style={{ marginTop: 4, fontFamily: Fonts.medium, fontSize: 14, color: Colors.muted }}>
        Carrier performance · Selected date
      </Text>

      <View style={{ marginTop: 16, backgroundColor: Colors.hero, borderRadius: 22, padding: 16 }}>
        <Text style={{ fontFamily: Fonts.medium, fontSize: 13, color: '#D9D4EA' }}>Period premium</Text>
        <Text style={{ marginTop: 8, fontFamily: Fonts.extrabold, fontSize: 34, color: Colors.white, letterSpacing: -1 }}>
          {money(param(params.premium)) || '$0.00'}
        </Text>
        <Text style={{ marginTop: 6, fontFamily: Fonts.medium, fontSize: 12, color: '#C9C3DC' }}>
          Written premium · {binds || '0'} policies bound
        </Text>
        <View style={{ marginTop: 14, flexDirection: 'row' }}>
          <View style={{ flex: 1 }}>
            <Text style={{ fontFamily: Fonts.medium, fontSize: 12, color: '#C9C3DC' }}>Commission</Text>
            <Text style={{ marginTop: 2, fontFamily: Fonts.bold, fontSize: 18, color: Colors.white }}>{money(param(params.commission)) || '$0.00'}</Text>
          </View>
          <View style={{ flex: 1 }}>
            <Text style={{ fontFamily: Fonts.medium, fontSize: 12, color: '#C9C3DC' }}>Broker fee</Text>
            <Text style={{ marginTop: 2, fontFamily: Fonts.bold, fontSize: 18, color: Colors.white }}>{money(param(params.broker)) || '$0.00'}</Text>
          </View>
        </View>
      </View>

      <View style={{ marginTop: 12, backgroundColor: Colors.white, borderRadius: 22, paddingHorizontal: 16, paddingTop: 14, paddingBottom: 4 }}>
        <View style={{ flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', marginBottom: 4 }}>
          <Text style={{ fontFamily: Fonts.extrabold, fontSize: 18, color: Colors.navy }}>Book snapshot</Text>
          <Text style={{ fontFamily: Fonts.semibold, fontSize: 13, color: Colors.purple }}>As of today</Text>
        </View>
        {bookRows.map(([label, value]) => (
          <View key={label} style={{ paddingVertical: 12, borderTopWidth: 1, borderTopColor: Colors.border, flexDirection: 'row', justifyContent: 'space-between', gap: 12 }}>
            <Text style={{ fontFamily: Fonts.medium, fontSize: 14, color: Colors.navy }}>{label}</Text>
            <Text style={{ fontFamily: Fonts.semibold, fontSize: 14, color: Colors.navy }}>{value}</Text>
          </View>
        ))}
      </View>
      <Text style={{ marginTop: 10, fontFamily: Fonts.medium, fontSize: 12, lineHeight: 18, color: Colors.muted }}>
        Book values are point-in-time; period values follow the date filter.
      </Text>
      <Pressable
        onPress={() => {
          void hapticSelection();
          void openCrmUrl(crmInsuranceUrl());
        }}
        style={{ marginTop: 16, minHeight: 52, borderRadius: 16, backgroundColor: Colors.purple, alignItems: 'center', justifyContent: 'center' }}
      >
        <Text style={{ fontFamily: Fonts.semibold, fontSize: 16, color: Colors.white }}>Open CRM Insurance</Text>
      </Pressable>
    </ScrollView>
  );
}
