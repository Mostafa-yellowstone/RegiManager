import { useLocalSearchParams, useRouter } from 'expo-router';
import { Pressable, ScrollView, Text, View } from 'react-native';

import { crmHomeUrl, crmInsuranceUrl, openCrmUrl } from '@/lib/crmLinks';
import { hapticSelection } from '@/lib/haptics';
import { usePulseScale } from '@/lib/responsive';
import { Colors, Fonts } from '@/lib/theme';

function param(value: string | string[] | undefined) {
  if (Array.isArray(value)) return value[0] || '';
  return value || '';
}

export default function RecordScreen() {
  const router = useRouter();
  const { fs } = usePulseScale();
  const params = useLocalSearchParams<{
    kind?: string;
    title?: string;
    client?: string;
    clientId?: string;
    office?: string;
    status?: string;
    rows?: string;
  }>();
  const title = param(params.title) || 'Record';
  const status = param(params.status) || 'Open';
  const kind = param(params.kind);
  let rows: Array<[string, string]> = [];
  try {
    const parsed = JSON.parse(param(params.rows) || '[]');
    if (Array.isArray(parsed)) rows = parsed.filter((row) => Array.isArray(row) && row[1]);
  } catch {
    rows = [];
  }
  const done = /complete|active|bound|approved/i.test(status);

  return (
    <ScrollView style={{ flex: 1, backgroundColor: Colors.canvas }} contentContainerStyle={{ padding: 16, paddingBottom: 40 }}>
      <Pressable
        accessibilityRole="button"
        accessibilityLabel="Back"
        onPress={() => router.back()}
        style={{ alignSelf: 'flex-start', backgroundColor: Colors.purpleSoft, borderRadius: 999, paddingHorizontal: 12, minHeight: 36, justifyContent: 'center' }}
      >
        <Text style={{ fontFamily: Fonts.semibold, fontSize: 13, color: Colors.purple }}>{'‹  Back'}</Text>
      </Pressable>
      <Text style={{ marginTop: 16, fontFamily: Fonts.extrabold, fontSize: fs(32), color: Colors.navy, letterSpacing: -0.6 }}>
        {title}
      </Text>
      <Text style={{ marginTop: 4, fontFamily: Fonts.medium, fontSize: fs(14), color: Colors.muted }}>
        {[param(params.client), param(params.clientId) ? `Client #${param(params.clientId)}` : ''].filter(Boolean).join(' · ')}
      </Text>
      <View style={{ alignSelf: 'flex-start', marginTop: 10, backgroundColor: Colors.purpleSoft, borderRadius: 999, paddingHorizontal: 10, paddingVertical: 4 }}>
        <Text style={{ fontFamily: Fonts.semibold, fontSize: 12, color: Colors.purple }}>Read-only</Text>
      </View>

      <View style={{ marginTop: 16, backgroundColor: Colors.white, borderRadius: 22, padding: 16 }}>
        <View style={{ flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center' }}>
          <Text style={{ fontFamily: Fonts.extrabold, fontSize: fs(18), color: Colors.navy }}>Service details</Text>
          <View style={{ backgroundColor: done ? Colors.greenSoft : Colors.orangeSoft, borderRadius: 999, paddingHorizontal: 10, paddingVertical: 4 }}>
            <Text style={{ fontFamily: Fonts.semibold, fontSize: 12, color: done ? Colors.greenDeep : Colors.orangeDeep }}>
              {status}
            </Text>
          </View>
        </View>
        {rows.map(([label, value]) => (
          <View key={label} style={{ marginTop: 12, paddingTop: 12, borderTopWidth: 1, borderTopColor: Colors.border, flexDirection: 'row', justifyContent: 'space-between', gap: 12 }}>
            <Text style={{ fontFamily: Fonts.medium, fontSize: fs(14), color: Colors.muted }}>{label}</Text>
            <Text style={{ flex: 1, textAlign: 'right', fontFamily: Fonts.semibold, fontSize: fs(14), color: Colors.navy }}>{value}</Text>
          </View>
        ))}
      </View>

      <Text style={{ marginTop: 22, fontFamily: Fonts.extrabold, fontSize: fs(20), color: Colors.navy }}>Activity</Text>
      <View style={{ marginTop: 12, backgroundColor: Colors.white, borderRadius: 22, padding: 16 }}>
        <Text style={{ fontFamily: Fonts.bold, fontSize: fs(15), color: Colors.navy }}>
          {kind === 'insurance' ? 'Policy on file' : 'Service on file'}
        </Text>
        <Text style={{ marginTop: 4, fontFamily: Fonts.medium, fontSize: fs(13), color: Colors.muted }}>
          Status {status}. Pulse does not change this record.
        </Text>
      </View>

      <Pressable
        accessibilityRole="button"
        onPress={() => {
          void hapticSelection();
          void openCrmUrl(kind === 'insurance' ? crmInsuranceUrl() : crmHomeUrl());
        }}
        style={{ marginTop: 16, minHeight: 48, borderRadius: 16, backgroundColor: Colors.purple, alignItems: 'center', justifyContent: 'center' }}
      >
        <Text style={{ fontFamily: Fonts.bold, fontSize: 15, color: Colors.white }}>Open in RegiManager</Text>
      </Pressable>
    </ScrollView>
  );
}
