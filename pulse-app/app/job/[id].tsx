import { useLocalSearchParams, useRouter } from 'expo-router';
import { Pressable, ScrollView, Text, View } from 'react-native';

import { BackButton, screenContent, useScreenTop } from '@/components/pulse/ScreenChrome';
import { jobStatusLabel } from '@/data/repositories/workRepository';
import { crmHomeUrl, openCrmUrl } from '@/lib/crmLinks';
import { formatMoney } from '@/lib/format';
import { hapticSelection } from '@/lib/haptics';
import { Colors, Fonts } from '@/lib/theme';

function param(value: string | string[] | undefined) {
  if (Array.isArray(value)) return value[0] || '';
  return value || '';
}

export default function JobScreen() {
  const router = useRouter();
  const top = useScreenTop();
  const params = useLocalSearchParams<{
    id: string;
    title?: string;
    customer?: string;
    person?: string;
    status?: string;
    kind?: string;
    amount?: string;
    date?: string;
    detail?: string;
  }>();

  const status = jobStatusLabel(param(params.status));
  const amount = Number(param(params.amount) || 0);
  const person = param(params.person);
  const next =
    status === 'Waiting'
      ? 'Waiting on the desk'
      : status === 'Needs you'
        ? 'Needs a person to pick it up'
        : status === 'Done'
          ? 'Done'
          : status === 'Refunded'
            ? 'Refunded'
            : status || 'Open';

  const rows = [
    { label: 'Kind', value: param(params.kind) },
    { label: 'Customer', value: param(params.customer) },
    { label: 'Person', value: person || 'Unassigned' },
    { label: 'When', value: param(params.date) },
    { label: 'Status', value: status },
    { label: 'Next step', value: next },
    { label: 'Reference', value: param(params.detail) },
    { label: 'Amount', value: amount ? formatMoney(amount) : '' },
  ].filter((row) => row.value);

  return (
    <ScrollView style={{ flex: 1, backgroundColor: Colors.canvas }} contentContainerStyle={{ ...screenContent(top), gap: 12 }}>
      <BackButton onPress={() => router.back()} />
      <Text style={{ fontFamily: Fonts.extrabold, fontSize: 26, color: Colors.navy, letterSpacing: -0.4 }}>
        {param(params.title) || 'Job'}
      </Text>
      <View
        style={{
          backgroundColor: Colors.white,
          borderRadius: 16,
          borderWidth: 1,
          borderColor: Colors.border,
          padding: 16,
          gap: 12,
        }}
      >
        {rows.map((row) => (
          <View key={row.label}>
            <Text style={{ fontFamily: Fonts.medium, fontSize: 12, color: Colors.muted }}>{row.label}</Text>
            <Text style={{ marginTop: 2, fontFamily: Fonts.bold, fontSize: 16, color: Colors.navy }}>{row.value}</Text>
          </View>
        ))}
      </View>
      <Text style={{ fontFamily: Fonts.medium, fontSize: 13, color: Colors.muted }}>
        Pulse is read-only. Changes to this job are made in RegiManager.
      </Text>
      <Pressable
        accessibilityRole="button"
        accessibilityLabel="Open this job in RegiManager"
        onPress={() => {
          void hapticSelection();
          void openCrmUrl(crmHomeUrl());
        }}
        style={{ minHeight: 48, borderRadius: 16, backgroundColor: Colors.purple, alignItems: 'center', justifyContent: 'center' }}
      >
        <Text style={{ fontFamily: Fonts.bold, fontSize: 15, color: Colors.white }}>Open in RegiManager</Text>
      </Pressable>
    </ScrollView>
  );
}
