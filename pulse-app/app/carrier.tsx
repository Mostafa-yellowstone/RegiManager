import { useLocalSearchParams, useRouter } from 'expo-router';
import { Pressable, ScrollView, Text, View } from 'react-native';

import { crmInsuranceUrl, openCrmUrl } from '@/lib/crmLinks';
import { formatMoney } from '@/lib/format';
import { hapticSelection } from '@/lib/haptics';
import { Colors, Fonts } from '@/lib/theme';

function param(value: string | string[] | undefined) {
  if (Array.isArray(value)) return value[0] || '';
  return value || '';
}

export default function CarrierScreen() {
  const router = useRouter();
  const params = useLocalSearchParams<{
    name?: string;
    binds?: string;
    active?: string;
    premium?: string;
    commission?: string;
    broker?: string;
  }>();
  const rows = [
    ['Binds in range', param(params.binds)],
    ['Active policies', param(params.active)],
    ['Period premium', param(params.premium) ? formatMoney(Number(param(params.premium))) : ''],
    ['Commission', param(params.commission) ? formatMoney(Number(param(params.commission))) : ''],
    ['Broker fee', param(params.broker) ? formatMoney(Number(param(params.broker))) : ''],
  ].filter((row) => row[1]);

  return (
    <ScrollView style={{ flex: 1, backgroundColor: Colors.canvas }} contentContainerStyle={{ padding: 16, paddingBottom: 40 }}>
      <Pressable accessibilityLabel="Back" onPress={() => router.back()} style={{ alignSelf: 'flex-start', backgroundColor: Colors.purpleSoft, borderRadius: 999, paddingHorizontal: 12, minHeight: 36, justifyContent: 'center' }}>
        <Text style={{ fontFamily: Fonts.semibold, fontSize: 13, color: Colors.purple }}>{'‹  Back'}</Text>
      </Pressable>
      <Text style={{ marginTop: 16, fontFamily: Fonts.extrabold, fontSize: 32, color: Colors.navy, letterSpacing: -0.6 }}>
        {param(params.name) || 'Carrier'}
      </Text>
      <Text style={{ marginTop: 4, fontFamily: Fonts.medium, fontSize: 14, color: Colors.muted }}>
        Carrier performance · read-only
      </Text>
      <View style={{ marginTop: 16, backgroundColor: Colors.white, borderRadius: 22, padding: 16 }}>
        {rows.map(([label, value]) => (
          <View key={label} style={{ paddingVertical: 10, borderTopWidth: 1, borderTopColor: Colors.border, flexDirection: 'row', justifyContent: 'space-between' }}>
            <Text style={{ fontFamily: Fonts.medium, fontSize: 14, color: Colors.muted }}>{label}</Text>
            <Text style={{ fontFamily: Fonts.semibold, fontSize: 14, color: Colors.navy }}>{value}</Text>
          </View>
        ))}
      </View>
      <Pressable
        onPress={() => {
          void hapticSelection();
          void openCrmUrl(crmInsuranceUrl());
        }}
        style={{ marginTop: 16, minHeight: 48, borderRadius: 16, backgroundColor: Colors.purple, alignItems: 'center', justifyContent: 'center' }}
      >
        <Text style={{ fontFamily: Fonts.bold, color: Colors.white }}>Open in RegiManager</Text>
      </Pressable>
    </ScrollView>
  );
}
