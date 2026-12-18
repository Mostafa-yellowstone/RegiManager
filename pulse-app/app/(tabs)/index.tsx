import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useFocusEffect, useRouter } from 'expo-router';
import { useCallback } from 'react';
import { Alert, Pressable, RefreshControl, ScrollView, Text, View } from 'react-native';

import { ConnectedDateRangeSelector } from '@/components/pulse/ConnectedDateRangeSelector';
import { SkeletonBlock } from '@/components/pulse/SkeletonBlock';
import { Sparkline } from '@/components/pulse/Sparkline';
import { listOwnerAgents } from '@/data/repositories/agentsRepository';
import { getPulseDashboard } from '@/data/repositories/metricsRepository';
import { fetchOwnerNotifications } from '@/lib/api';
import { useAuth } from '@/lib/auth';
import { formatMoney } from '@/lib/format';
import { hapticLight, hapticSelection } from '@/lib/haptics';
import { buildAttentionItems, type AttentionItem } from '@/lib/ownerInsights';
import { usePulseScale } from '@/lib/responsive';
import { Colors, Fonts } from '@/lib/theme';
import { useDateRangeStore } from '@/stores/dateRangeStore';
import { useDeskStore } from '@/stores/deskStore';
import type { AgentRosterRow, FinancialOverview } from '@/types/models';

export default function PulseScreen() {
  const router = useRouter();
  const queryClient = useQueryClient();
  const { selectedOrg, organizations, selectOrganization, user } = useAuth();
  const { fs, pad } = usePulseScale();
  const preset = useDateRangeStore((s) => s.preset);
  const customStart = useDateRangeStore((s) => s.customStart);
  const customEnd = useDateRangeStore((s) => s.customEnd);
  const setKind = useDeskStore((s) => s.setKind);
  const setStatus = useDeskStore((s) => s.setStatus);

  const dash = useQuery({
    queryKey: ['pulse-home', selectedOrg?.id, preset, customStart, customEnd],
    queryFn: () => getPulseDashboard('all', preset),
    enabled: Boolean(selectedOrg?.id),
    staleTime: 0,
  });

  const agentsQuery = useQuery({
    queryKey: ['pulse-agents', selectedOrg?.id],
    queryFn: () => listOwnerAgents(),
    enabled: Boolean(selectedOrg?.id),
    staleTime: 0,
  });

  const alertsQuery = useQuery({
    queryKey: ['pulse-alerts', selectedOrg?.id],
    queryFn: () => fetchOwnerNotifications(),
    enabled: Boolean(selectedOrg?.id),
  });

  const refetchDesk = dash.refetch;
  const refetchAgents = agentsQuery.refetch;
  useFocusEffect(
    useCallback(() => {
      void refetchDesk();
      void refetchAgents();
    }, [refetchDesk, refetchAgents]),
  );

  const overview = dash.data?.overview;
  const agents = agentsQuery.data?.agents ?? [];
  const lateAgents = agents.filter((agent) => agent.is_late);
  const here = agents.filter((agent) => agent.attendance_open).length;
  const onTime = agents.filter((agent) => agent.is_on_time).length;
  const attention = buildAttentionItems({
    overview,
    agents,
    spaceSummaries: dash.data?.space_summaries,
  });
  const unread = Number(alertsQuery.data?.unread_count || 0);
  const firstName = (user?.full_name || user?.username || '').trim().split(/\s+/)[0] || '';
  const initial = (firstName || 'P').slice(0, 1).toUpperCase();
  const opening = deskOpening(firstName, lateAgents, attention);
  const followUps = attention.filter((item) => item.id !== (lateAgents.length ? 'late-staff' : attention[0]?.id));

  async function onPickOrg() {
    if (organizations.length < 2) return;
    await hapticSelection();
    Alert.alert(
      'Switch office',
      undefined,
      organizations.map((org) => ({
        text: org.city ? `${org.name} · ${org.city}` : org.name,
        onPress: () => {
          void selectOrganization(org.id);
        },
      })),
    );
  }

  function openJobs() {
    setKind('desk');
    setStatus('all');
    router.navigate('/(tabs)/sales');
  }

  return (
    <View style={{ flex: 1, backgroundColor: Colors.cream }}>
      <ScrollView
        contentContainerStyle={{ padding: pad, paddingBottom: 120 }}
        refreshControl={
          <RefreshControl
            refreshing={(dash.isFetching || agentsQuery.isFetching) && !dash.isLoading}
            onRefresh={() => {
              void hapticLight();
              void dash.refetch();
              void agentsQuery.refetch();
              void queryClient.invalidateQueries({ queryKey: ['pulse-alerts'] });
            }}
            tintColor={Colors.teal}
          />
        }
      >
        <View style={{ flexDirection: 'row', alignItems: 'center', gap: 12 }}>
          <Pressable onPress={() => void onPickOrg()} style={{ flex: 1 }}>
            <Text numberOfLines={1} style={{ fontFamily: Fonts.semibold, fontSize: fs(16), color: Colors.navy }}>
              {selectedOrg?.name || 'No office'}
            </Text>
            {selectedOrg?.city ? (
              <Text style={{ marginTop: 2, fontFamily: Fonts.medium, fontSize: fs(13), color: Colors.muted }}>
                {selectedOrg.city}
                {organizations.length > 1 ? ' · switch' : ''}
              </Text>
            ) : null}
          </Pressable>
          <Pressable
            accessibilityLabel="Alerts"
            onPress={() => {
              void hapticLight();
              router.push('/alerts' as any);
            }}
            style={iconButton}
          >
            <Text style={{ fontFamily: Fonts.bold, color: Colors.navy }}>!</Text>
            {unread > 0 ? (
              <View style={badge}>
                <Text style={{ color: Colors.white, fontFamily: Fonts.bold, fontSize: 9 }}>
                  {unread > 9 ? '9+' : unread}
                </Text>
              </View>
            ) : null}
          </Pressable>
          <Pressable
            accessibilityLabel="Settings"
            onPress={() => {
              void hapticLight();
              router.push('/settings');
            }}
            style={[iconButton, { borderRadius: 20 }]}
          >
            <Text style={{ fontFamily: Fonts.extrabold, color: Colors.navy }}>{initial}</Text>
          </Pressable>
        </View>

        <View style={{ marginTop: 18 }}>
          <ConnectedDateRangeSelector />
        </View>

        {!selectedOrg?.id ? (
          <StatusLine title="No office" body="Sign in with an owner account to open this desk." />
        ) : dash.isError ? (
          <StatusLine
            title="Could not load the desk"
            body={(dash.error as Error)?.message || 'Check the connection and try again.'}
            action="Retry"
            onAction={() => void dash.refetch()}
          />
        ) : dash.isLoading || !overview ? (
          <View style={{ gap: 12, marginTop: 22 }}>
            <SkeletonBlock height={72} />
            <SkeletonBlock height={180} />
          </View>
        ) : (
          <View style={{ marginTop: 22 }}>
            <Text
              style={{
                fontFamily: Fonts.semibold,
                fontSize: fs(26),
                lineHeight: fs(32),
                letterSpacing: -0.5,
                color: Colors.navy,
              }}
            >
              {opening}
            </Text>
            <Text
              style={{
                marginTop: 10,
                fontFamily: Fonts.medium,
                fontSize: fs(17),
                lineHeight: fs(24),
                color: Colors.navy,
              }}
            >
              {moneySentence(overview)}
            </Text>

            {followUps.map((item) => (
              <Pressable
                key={item.id}
                onPress={() => {
                  void hapticSelection();
                  router.navigate(item.href);
                }}
                style={{ marginTop: 12 }}
              >
                <Text style={{ fontFamily: Fonts.semibold, fontSize: fs(15), color: Colors.blue }}>
                  {item.title}
                </Text>
                <Text style={{ marginTop: 2, fontFamily: Fonts.medium, fontSize: fs(14), color: Colors.muted }}>
                  {item.body}
                </Text>
              </Pressable>
            ))}

            <View style={{ marginTop: 28 }}>
              <LedgerRow
                label="DMV profit"
                hint="Processing fee"
                value={formatMoney(overview.dmv_net_profit)}
                onPress={() => router.navigate('/(tabs)/expenses')}
              />
              <LedgerRow
                label="Insurance profit"
                hint="Commission plus broker fee"
                value={formatMoney(overview.insurance_profit)}
                onPress={() => router.navigate('/(tabs)/insurance')}
              />
              <LedgerRow
                label="Money in"
                hint="Bank deposits"
                value={overview.cashflow_available ? formatMoney(overview.bank_income) : 'Not ready'}
                onPress={() => router.navigate('/(tabs)/expenses')}
              />
              <LedgerRow
                label="Money out"
                hint="Bank expenses"
                value={overview.cashflow_available ? formatMoney(overview.bank_expenses) : 'Not ready'}
                onPress={() => router.navigate('/(tabs)/expenses')}
              />
              <LedgerRow
                label="What's left"
                hint="Money in minus money out"
                value={overview.cashflow_available ? formatMoney(overview.net_cash_flow) : 'Not ready'}
                emphasis
                series={overview.series.map((point) => point.value)}
                onPress={() => router.navigate('/(tabs)/expenses')}
              />
            </View>

            <Pressable
              onPress={() => {
                void hapticSelection();
                router.navigate('/(tabs)/staff');
              }}
              style={{ marginTop: 28 }}
            >
              <Text style={{ fontFamily: Fonts.medium, fontSize: fs(12), color: Colors.muted }}>Today</Text>
              <Text style={{ marginTop: 4, fontFamily: Fonts.semibold, fontSize: fs(16), color: Colors.navy }}>
                {here} on duty · {onTime} on time
                {lateAgents.length ? ` · ${lateAgents.length} late` : ''}
              </Text>
            </Pressable>

            {overview.records_count || overview.insurance_bound_count ? (
              <View style={{ marginTop: 16 }}>
                <Text style={{ fontFamily: Fonts.medium, fontSize: fs(12), color: Colors.muted }}>This range</Text>
                <View style={{ marginTop: 4, flexDirection: 'row', gap: 18 }}>
                  {overview.records_count ? (
                    <Pressable
                      onPress={() => {
                        void hapticSelection();
                        openJobs();
                      }}
                    >
                      <Text style={{ fontFamily: Fonts.semibold, fontSize: fs(16), color: Colors.blue }}>
                        {overview.records_count} DMV jobs
                      </Text>
                    </Pressable>
                  ) : null}
                  {overview.insurance_bound_count ? (
                    <Pressable
                      onPress={() => {
                        void hapticSelection();
                        router.navigate('/(tabs)/insurance');
                      }}
                    >
                      <Text style={{ fontFamily: Fonts.semibold, fontSize: fs(16), color: Colors.blue }}>
                        {overview.insurance_bound_count} binds
                      </Text>
                    </Pressable>
                  ) : null}
                </View>
              </View>
            ) : null}
          </View>
        )}
      </ScrollView>
    </View>
  );
}

function deskOpening(firstName: string, lateAgents: AgentRosterRow[], attention: AttentionItem[]) {
  const who = firstName ? `${firstName}, ` : '';
  if (lateAgents.length) {
    const names = lateAgents
      .slice(0, 2)
      .map((agent) => agent.name.split(/\s+/)[0] || agent.name)
      .join(' and ');
    const extra = lateAgents.length > 2 ? ` and ${lateAgents.length - 2} more` : '';
    const verb = lateAgents.length === 1 ? 'is' : 'are';
    return `${who}${names}${extra} ${verb} late.`;
  }
  const lead = attention[0];
  if (lead) return `${who}${lead.title}. ${lead.body}`;
  return firstName ? `${firstName}, nothing needs you right now.` : 'Nothing needs you right now.';
}

function moneySentence(overview: FinancialOverview) {
  if (!overview.cashflow_available) {
    return overview.cashflow_warning || 'Bank lines are incomplete, so what’s left is not ready.';
  }
  const left = formatMoney(overview.net_cash_flow);
  const delta = overview.left_delta_pct;
  if (typeof delta === 'number' && Math.abs(delta) >= 10) {
    const direction = delta < 0 ? 'down' : 'up';
    return `What’s left is ${left}, ${direction} ${Math.round(Math.abs(delta))}% from the previous period.`;
  }
  return `What’s left is ${left}.`;
}

function LedgerRow({
  label,
  hint,
  value,
  emphasis,
  series,
  onPress,
}: {
  label: string;
  hint: string;
  value: string;
  emphasis?: boolean;
  series?: number[];
  onPress: () => void;
}) {
  const { fs } = usePulseScale();
  return (
    <Pressable
      onPress={() => {
        void hapticSelection();
        onPress();
      }}
      style={{
        flexDirection: 'row',
        alignItems: 'center',
        gap: 12,
        paddingVertical: 14,
        borderTopWidth: 1,
        borderTopColor: Colors.border,
      }}
    >
      <View style={{ flex: 1 }}>
        <Text style={{ fontFamily: emphasis ? Fonts.bold : Fonts.semibold, fontSize: fs(15), color: Colors.navy }}>
          {label}
        </Text>
        <Text style={{ marginTop: 2, fontFamily: Fonts.medium, fontSize: fs(12), color: Colors.muted }}>{hint}</Text>
      </View>
      {emphasis && series && series.length > 1 ? <Sparkline color={Colors.teal} values={series} width={72} height={28} /> : null}
      <Text
        style={{
          fontFamily: emphasis ? Fonts.extrabold : Fonts.semibold,
          fontSize: fs(emphasis ? 18 : 15),
          color: Colors.navy,
        }}
      >
        {value}
      </Text>
    </Pressable>
  );
}

function StatusLine({
  title,
  body,
  action,
  onAction,
}: {
  title: string;
  body: string;
  action?: string;
  onAction?: () => void;
}) {
  return (
    <View style={{ marginTop: 28 }}>
      <Text style={{ fontFamily: Fonts.semibold, fontSize: 20, color: Colors.navy }}>{title}</Text>
      <Text style={{ marginTop: 6, fontFamily: Fonts.medium, fontSize: 15, lineHeight: 22, color: Colors.muted }}>{body}</Text>
      {action && onAction ? (
        <Pressable onPress={onAction} style={{ marginTop: 12 }}>
          <Text style={{ fontFamily: Fonts.bold, color: Colors.blue }}>{action}</Text>
        </Pressable>
      ) : null}
    </View>
  );
}

const iconButton = {
  width: 40,
  height: 40,
  borderRadius: 20,
  alignItems: 'center' as const,
  justifyContent: 'center' as const,
  backgroundColor: Colors.white,
  borderWidth: 1,
  borderColor: Colors.border,
};

const badge = {
  position: 'absolute' as const,
  top: 2,
  right: 2,
  minWidth: 16,
  height: 16,
  borderRadius: 8,
  paddingHorizontal: 3,
  backgroundColor: Colors.orange,
  alignItems: 'center' as const,
  justifyContent: 'center' as const,
};
