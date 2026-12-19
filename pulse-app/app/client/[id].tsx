import { useQuery } from '@tanstack/react-query';
import { useLocalSearchParams, useRouter } from 'expo-router';
import { ActivityIndicator, Pressable, ScrollView, Text, View } from 'react-native';

import { fetchOwnerClient } from '@/lib/api';
import { hapticSelection } from '@/lib/haptics';
import { usePulseScale } from '@/lib/responsive';
import { Colors, Fonts } from '@/lib/theme';

type PolicyRow = {
  id: number;
  policy_number: string;
  stage: string;
  status: string;
  company: string;
  premium: string;
  commission: string;
  broker_fee: string;
};

type DmvRow = {
  id: number;
  receipt_number: string;
  service_type: string;
  status: string;
  transaction_date: string | null;
  processing_fee: string;
  service_fee: string;
};

type Detail = {
  client: {
    name: string;
    office_name: string;
    phone: string;
    email: string;
    business_name: string;
    is_commercial: boolean;
  };
  policies: PolicyRow[];
  dmv_records: DmvRow[];
};

export default function ClientProfileScreen() {
  const router = useRouter();
  const { id } = useLocalSearchParams<{ id: string }>();
  const { fs } = usePulseScale();
  const clientId = Number(id);
  const detail = useQuery({
    queryKey: ['owner-client', clientId],
    queryFn: () => fetchOwnerClient(clientId) as Promise<Detail>,
    enabled: Number.isFinite(clientId),
  });

  if (detail.isLoading) {
    return (
      <View style={{ flex: 1, alignItems: 'center', justifyContent: 'center', backgroundColor: Colors.canvas }}>
        <ActivityIndicator color={Colors.purple} />
      </View>
    );
  }

  if (detail.isError || !detail.data) {
    return (
      <View style={{ flex: 1, backgroundColor: Colors.canvas, padding: 20 }}>
        <Back onPress={() => router.back()} />
        <Text style={{ marginTop: 16, fontFamily: Fonts.bold, fontSize: fs(18), color: Colors.navy }}>Client unavailable</Text>
        <Pressable onPress={() => void detail.refetch()} style={{ marginTop: 12, minHeight: 44 }}>
          <Text style={{ fontFamily: Fonts.semibold, color: Colors.purple }}>Try again</Text>
        </Pressable>
      </View>
    );
  }

  const { client, policies, dmv_records: records } = detail.data;
  const history = [
    ...records.map((record) => ({
      key: `dmv-${record.id}`,
      title: record.service_type || 'DMV service',
      meta: `DMV · ${record.transaction_date || 'No date'}`,
      status: record.status || 'Open',
      href: {
        pathname: '/record' as const,
        params: {
          kind: 'dmv',
          title: record.service_type || 'Vehicle registration',
          client: client.name,
          clientId: String(clientId),
          office: client.office_name,
          status: record.status,
          rows: JSON.stringify([
            ['Service ID', record.receipt_number || String(record.id)],
            ['Service type', 'DMV'],
            ['Office', client.office_name],
            ['Service date', record.transaction_date || ''],
            ['Processing', record.processing_fee],
            ['Service fee', record.service_fee],
          ]),
        },
      },
    })),
    ...policies.map((policy) => ({
      key: `pol-${policy.id}`,
      title: policy.company ? `${policy.company}` : 'Auto insurance',
      meta: `Insurance · ${policy.policy_number || 'No number'}`,
      status: policy.status || policy.stage || 'Open',
      href: {
        pathname: '/record' as const,
        params: {
          kind: 'insurance',
          title: 'Auto insurance',
          client: client.name,
          clientId: String(clientId),
          office: client.office_name,
          status: policy.status || policy.stage,
          rows: JSON.stringify([
            ['Policy', policy.policy_number || String(policy.id)],
            ['Carrier', policy.company || ''],
            ['Stage', policy.stage || ''],
            ['Status', policy.status || ''],
            ['Premium', policy.premium],
            ['Commission', policy.commission],
            ['Broker fee', policy.broker_fee],
            ['Office', client.office_name],
          ]),
        },
      },
    })),
  ];

  return (
    <ScrollView style={{ flex: 1, backgroundColor: Colors.canvas }} contentContainerStyle={{ padding: 16, paddingBottom: 40 }}>
      <Back onPress={() => router.back()} />
      <Text style={{ marginTop: 16, fontFamily: Fonts.extrabold, fontSize: fs(32), color: Colors.navy, letterSpacing: -0.6 }}>
        Client profile
      </Text>
      <Text style={{ marginTop: 4, fontFamily: Fonts.medium, fontSize: fs(14), color: Colors.muted }}>
        {client.office_name} office
      </Text>

      <View style={{ marginTop: 16, backgroundColor: Colors.white, borderRadius: 22, padding: 16 }}>
        <View style={{ flexDirection: 'row', justifyContent: 'space-between', alignItems: 'flex-start', gap: 8 }}>
          <Text style={{ flex: 1, fontFamily: Fonts.extrabold, fontSize: fs(22), color: Colors.navy }}>{client.name}</Text>
          <View style={{ backgroundColor: Colors.purpleSoft, borderRadius: 999, paddingHorizontal: 10, paddingVertical: 4 }}>
            <Text style={{ fontFamily: Fonts.semibold, fontSize: fs(12), color: Colors.purple }}>Read-only</Text>
          </View>
        </View>
        <Text style={{ marginTop: 6, fontFamily: Fonts.medium, fontSize: fs(13), color: Colors.muted }}>
          Client #{clientId}
        </Text>
        <Field label="Email" value={client.email} fs={fs} />
        <Field label="Phone" value={client.phone} fs={fs} />
        <Field label="Office" value={client.office_name} fs={fs} />
        {client.business_name ? <Field label="Company" value={client.business_name} fs={fs} /> : null}
      </View>

      <View style={{ marginTop: 12, backgroundColor: Colors.purpleSoft, borderRadius: 16, padding: 14 }}>
        <Text style={{ fontFamily: Fonts.medium, fontSize: fs(13), color: Colors.purpleDeep, lineHeight: fs(18) }}>
          You can view client details and service history, but can't make changes.
        </Text>
      </View>

      <View style={{ marginTop: 22, flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center' }}>
        <Text style={{ fontFamily: Fonts.extrabold, fontSize: fs(20), color: Colors.navy }}>Service history</Text>
        <Text style={{ fontFamily: Fonts.medium, fontSize: fs(13), color: Colors.muted }}>
          {history.length} record{history.length === 1 ? '' : 's'}
        </Text>
      </View>

      {history.length === 0 ? (
        <View style={{ marginTop: 12, backgroundColor: Colors.white, borderRadius: 20, padding: 16 }}>
          <Text style={{ fontFamily: Fonts.medium, fontSize: fs(14), color: Colors.muted }}>
            No DMV or insurance records are linked to this client.
          </Text>
        </View>
      ) : (
        <View style={{ marginTop: 12, backgroundColor: Colors.white, borderRadius: 22, paddingHorizontal: 16 }}>
          {history.map((item, index) => (
            <Pressable
              key={item.key}
              accessibilityRole="button"
              onPress={() => {
                void hapticSelection();
                router.push(item.href as any);
              }}
              style={{
                paddingVertical: 14,
                borderTopWidth: index === 0 ? 0 : 1,
                borderTopColor: Colors.border,
                flexDirection: 'row',
                alignItems: 'center',
                gap: 12,
              }}
            >
              <View style={{ flex: 1 }}>
                <Text style={{ fontFamily: Fonts.bold, fontSize: fs(16), color: Colors.navy }}>{item.title}</Text>
                <Text style={{ marginTop: 2, fontFamily: Fonts.medium, fontSize: fs(12), color: Colors.muted }}>{item.meta}</Text>
              </View>
              <Text style={{ fontFamily: Fonts.bold, fontSize: fs(14), color: Colors.navy }}>
                {labelStatus(item.status)} {'>'}
              </Text>
            </Pressable>
          ))}
        </View>
      )}
    </ScrollView>
  );
}

function Back({ onPress }: { onPress: () => void }) {
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityLabel="Back"
      onPress={onPress}
      style={{ alignSelf: 'flex-start', backgroundColor: Colors.purpleSoft, borderRadius: 999, paddingHorizontal: 12, minHeight: 36, justifyContent: 'center' }}
    >
      <Text style={{ fontFamily: Fonts.semibold, fontSize: 13, color: Colors.purple }}>{'‹  Back'}</Text>
    </Pressable>
  );
}

function Field({ label, value, fs }: { label: string; value: string; fs: (n: number) => number }) {
  if (!value) return null;
  return (
    <View style={{ marginTop: 12, paddingTop: 12, borderTopWidth: 1, borderTopColor: Colors.border, flexDirection: 'row', justifyContent: 'space-between', gap: 12 }}>
      <Text style={{ fontFamily: Fonts.medium, fontSize: fs(14), color: Colors.muted }}>{label}</Text>
      <Text style={{ flex: 1, textAlign: 'right', fontFamily: Fonts.semibold, fontSize: fs(14), color: Colors.navy }}>{value}</Text>
    </View>
  );
}

function labelStatus(status: string) {
  const key = (status || '').toLowerCase();
  if (key === 'completed' || key === 'active' || key === 'bound') return key === 'active' ? 'Active' : 'Completed';
  if (!status) return 'Open';
  return status.charAt(0).toUpperCase() + status.slice(1);
}
