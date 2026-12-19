import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useFocusEffect, useRouter } from 'expo-router';
import { useCallback } from 'react';
import { Alert, Pressable, RefreshControl, ScrollView, Text, View } from 'react-native';

import { ConnectedDateRangeSelector } from '@/components/pulse/ConnectedDateRangeSelector';
import { SkeletonBlock } from '@/components/pulse/SkeletonBlock';
import { listOwnerAgents } from '@/data/repositories/agentsRepository';
import { getPulseDashboard } from '@/data/repositories/metricsRepository';
import { fetchOwnerNotifications } from '@/lib/api';
import { useAuth } from '@/lib/auth';
import { formatMoney } from '@/lib/format';
import { hapticLight, hapticSelection } from '@/lib/haptics';
import { buildAttentionItems } from '@/lib/ownerInsights';
import { usePulseScale } from '@/lib/responsive';
import { Colors, Fonts } from '@/lib/theme';
import { useDateRangeStore } from '@/stores/dateRangeStore';
import { useDeskStore } from '@/stores/deskStore';
import type { FinancialOverview } from '@/types/models';

export default function PulseScreen() {
  const router = useRouter();
  const queryClient = useQueryClient();
  const { selectedOrg, organizations, selectOrganization, user } = useAuth();
  const { fs } = usePulseScale();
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
  const unread = Number(alertsQuery.data?.unread_count || 0);
  const initials = ownerInitials(user?.full_name || user?.username || '');
  const jobsWaiting = dash.data?.job_counts?.waiting || 0;
  const nyDate = new Intl.DateTimeFormat('en-US', {
    weekday: 'short',
    month: 'short',
    day: 'numeric',
    timeZone: 'America/New_York',
  }).format(new Date());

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

  return (
    <View style={{ flex: 1, backgroundColor: Colors.canvas }}>
      <ScrollView
        contentContainerStyle={{ paddingHorizontal: 16, paddingTop: 8, paddingBottom: 120 }}
        refreshControl={
          <RefreshControl
            refreshing={(dash.isFetching || agentsQuery.isFetching) && !dash.isLoading}
            onRefresh={() => {
              void hapticLight();
              void dash.refetch();
              void agentsQuery.refetch();
              void queryClient.invalidateQueries({ queryKey: ['pulse-alerts'] });
            }}
            tintColor={Colors.purple}
          />
        }
      >
        <View style={{ flexDirection: 'row', alignItems: 'center', gap: 10 }}>
          <Pressable onPress={() => void onPickOrg()} style={{ flex: 1, flexDirection: 'row', alignItems: 'center', gap: 10 }}>
            <View
              style={{
                width: 36,
                height: 36,
                borderRadius: 12,
                backgroundColor: Colors.hero,
                alignItems: 'center',
                justifyContent: 'center',
              }}
            >
              <Text style={{ color: Colors.white, fontFamily: Fonts.extrabold, fontSize: 13 }}>R</Text>
            </View>
            <View style={{ flex: 1 }}>
              <Text numberOfLines={1} style={{ fontFamily: Fonts.bold, fontSize: fs(15), color: Colors.navy }}>
                {selectedOrg?.name || 'No office'}
              </Text>
              <Text style={{ fontFamily: Fonts.medium, fontSize: fs(12), color: Colors.muted }}>Office overview</Text>
            </View>
          </Pressable>
          <Pressable
            accessibilityLabel="Profile and settings"
            accessibilityRole="button"
            onPress={() => {
              void hapticLight();
              router.push('/settings');
            }}
            style={{
              width: 44,
              height: 44,
              borderRadius: 22,
              backgroundColor: Colors.purpleSoft,
              alignItems: 'center',
              justifyContent: 'center',
            }}
          >
            <Text style={{ fontFamily: Fonts.bold, fontSize: 13, color: Colors.purple }}>{initials}</Text>
          </Pressable>
          <Pressable
            accessibilityLabel="Alerts"
            onPress={() => {
              void hapticLight();
              router.push('/alerts' as any);
            }}
            style={{
              width: 36,
              height: 36,
              borderRadius: 18,
              backgroundColor: Colors.purpleSoft,
              alignItems: 'center',
              justifyContent: 'center',
            }}
          >
            <Text style={{ fontFamily: Fonts.bold, color: Colors.purple }}>!</Text>
            {unread > 0 ? (
              <View
                style={{
                  position: 'absolute',
                  top: -2,
                  right: -2,
                  minWidth: 16,
                  height: 16,
                  borderRadius: 8,
                  backgroundColor: Colors.purple,
                  alignItems: 'center',
                  justifyContent: 'center',
                  paddingHorizontal: 3,
                }}
              >
                <Text style={{ color: Colors.white, fontFamily: Fonts.bold, fontSize: 9 }}>
                  {unread > 9 ? '9+' : unread}
                </Text>
              </View>
            ) : null}
          </Pressable>
        </View>

        <Pressable
          accessibilityLabel="Search organization clients"
          onPress={() => {
            void hapticLight();
            router.push('/clients' as any);
          }}
          style={{
            marginTop: 14,
            backgroundColor: Colors.white,
            borderRadius: 999,
            paddingHorizontal: 14,
            paddingVertical: 12,
            flexDirection: 'row',
            alignItems: 'center',
            justifyContent: 'space-between',
          }}
        >
          <Text style={{ fontFamily: Fonts.medium, fontSize: fs(14), color: Colors.muted }}>
            Search organization clients
          </Text>
          <Text style={{ fontFamily: Fonts.bold, color: Colors.muted }}>{'>'}</Text>
        </Pressable>

        <Text style={{ marginTop: 18, fontFamily: Fonts.extrabold, fontSize: fs(28), color: Colors.navy, letterSpacing: -0.6 }}>
          Your overview
        </Text>
        <Text style={{ marginTop: 2, fontFamily: Fonts.medium, fontSize: fs(13), color: Colors.muted }}>
          {nyDate} · New York time
        </Text>
        <View style={{ marginTop: 12 }}>
          <ConnectedDateRangeSelector />
        </View>

        {!selectedOrg?.id ? (
          <Empty title="No office" body="Sign in with an owner account to open this desk." />
        ) : dash.isError ? (
          <Empty
            title="Could not load the desk"
            body={(dash.error as Error)?.message || 'Check the connection and try again.'}
            action="Retry"
            onAction={() => void dash.refetch()}
          />
        ) : dash.isLoading || !overview ? (
          <View style={{ gap: 12, marginTop: 16 }}>
            <SkeletonBlock height={180} />
            <SkeletonBlock height={88} />
          </View>
        ) : (
          <OverviewBody
            overview={overview}
            lateCount={lateAgents.length}
            jobsWaiting={jobsWaiting}
            onPerformance={() => router.push('/performance' as any)}
            onJobs={() => {
              setKind('desk');
              setStatus('all');
              router.navigate('/(tabs)/sales');
            }}
            onPolicies={() => router.navigate('/(tabs)/insurance')}
            onAlerts={() => router.push('/alerts' as any)}
            fs={fs}
          />
        )}
      </ScrollView>
    </View>
  );
}

function OverviewBody({
  overview,
  lateCount,
  jobsWaiting,
  onPerformance,
  onJobs,
  onPolicies,
  onAlerts,
  fs,
}: {
  overview: FinancialOverview;
  lateCount: number;
  jobsWaiting: number;
  onPerformance: () => void;
  onJobs: () => void;
  onPolicies: () => void;
  onAlerts: () => void;
  fs: (n: number) => number;
}) {
  const badge = overview.badges.profit;
  const growth = badge && !badge.note ? badge.delta_pct : null;
  const parts = Math.abs(overview.dmv_net_profit) + Math.abs(overview.insurance_profit);
  const dmvShare = parts > 0 ? overview.dmv_net_profit / parts : 0.5;
  const attention = buildAttentionItems({ overview, agents: [], spaceSummaries: [] }).filter(
    (item) => item.id !== 'cashflow-unavailable',
  );

  return (
    <View style={{ marginTop: 14 }}>
      <View style={{ backgroundColor: Colors.hero, borderRadius: 24, padding: 18 }}>
        <View style={{ flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center' }}>
          <Text style={{ fontFamily: Fonts.medium, fontSize: fs(13), color: '#D9D4EA' }}>Operating profit</Text>
          {growth != null ? (
            <View style={{ backgroundColor: Colors.greenSoft, borderRadius: 999, paddingHorizontal: 8, paddingVertical: 4 }}>
              <Text style={{ fontFamily: Fonts.bold, fontSize: 12, color: Colors.greenDeep }}>
                {growth >= 0 ? '↑' : '↓'} {Math.abs(growth).toFixed(1)}%
              </Text>
            </View>
          ) : null}
        </View>
        <Text style={{ marginTop: 8, fontFamily: Fonts.extrabold, fontSize: fs(36), color: Colors.white, letterSpacing: -1 }}>
          {formatMoney(overview.net_profit)}
        </Text>
        <Text style={{ marginTop: 6, fontFamily: Fonts.medium, fontSize: fs(12), color: '#C9C3DC' }}>
          vs previous period · DMV + insurance profit
        </Text>
        <View style={{ marginTop: 10, height: 6, borderRadius: 3, backgroundColor: 'rgba(255,255,255,0.16)', flexDirection: 'row', overflow: 'hidden' }}>
          <View style={{ width: `${Math.max(0, Math.min(1, dmvShare)) * 100}%`, backgroundColor: Colors.purple }} />
          <View style={{ flex: 1, backgroundColor: '#8DDE86' }} />
        </View>
        <View style={{ marginTop: 12, flexDirection: 'row' }}>
          <View style={{ flex: 1 }}>
            <Text style={{ fontFamily: Fonts.medium, fontSize: fs(12), color: '#C9C3DC' }}>DMV processing</Text>
            <Text style={{ marginTop: 2, fontFamily: Fonts.bold, fontSize: fs(16), color: Colors.white }}>
              {wholeMoney(overview.dmv_net_profit)}
            </Text>
          </View>
          <View style={{ flex: 1 }}>
            <Text style={{ fontFamily: Fonts.medium, fontSize: fs(12), color: '#C9C3DC' }}>Insurance profit</Text>
            <Text style={{ marginTop: 2, fontFamily: Fonts.bold, fontSize: fs(16), color: Colors.white }}>
              {wholeMoney(overview.insurance_profit)}
            </Text>
          </View>
        </View>
        <Pressable onPress={onPerformance} style={{ marginTop: 12 }}>
          <Text style={{ fontFamily: Fonts.semibold, fontSize: fs(13), color: '#E4DFF8' }}>View performance {'>'}</Text>
        </Pressable>
      </View>

      <View style={{ marginTop: 12, flexDirection: 'row', gap: 10 }}>
        <Stat label="DMV records" value={String(overview.records_count)} onPress={onJobs} fs={fs} />
        <Stat
          label="Policies bound"
          value={String(overview.insurance_bound_count)}
          onPress={onPolicies}
          fs={fs}
        />
      </View>

      <View style={{ marginTop: 10, backgroundColor: Colors.white, borderRadius: 22, padding: 16, flexDirection: 'row' }}>
        <View style={{ flex: 1 }}>
          <Text style={{ fontFamily: Fonts.medium, fontSize: fs(13), color: Colors.muted }}>Net bank cash flow</Text>
          <Text style={{ marginTop: 8, fontFamily: Fonts.medium, fontSize: fs(12), color: Colors.mutedLight }}>
            {overview.cashflow_available ? `In ${wholeMoney(overview.bank_income)}` : 'Banking unavailable'}
          </Text>
        </View>
        <View style={{ alignItems: 'flex-end' }}>
          <Text style={{ fontFamily: Fonts.extrabold, fontSize: fs(22), color: Colors.navy }}>
            {overview.cashflow_available ? wholeMoney(overview.bank_net) : '—'}
          </Text>
          <Text style={{ marginTop: 8, fontFamily: Fonts.medium, fontSize: fs(12), color: Colors.mutedLight }}>
            {overview.cashflow_available ? `Out ${wholeMoney(overview.bank_expenses)}` : ''}
          </Text>
        </View>
      </View>

      <View style={{ marginTop: 18, flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center' }}>
        <Text style={{ fontFamily: Fonts.extrabold, fontSize: fs(20), color: Colors.navy }}>Needs attention</Text>
        <Pressable onPress={onAlerts}>
          <Text style={{ fontFamily: Fonts.semibold, fontSize: fs(13), color: Colors.purple }}>View all</Text>
        </Pressable>
      </View>
      {lateCount > 0 ? (
        <Notice
          title={`${lateCount} late clock-in${lateCount === 1 ? '' : 's'}`}
          body={`${jobsWaiting} jobs waiting · Review work and team`}
          onPress={onJobs}
          fs={fs}
        />
      ) : attention[0] ? (
        <Notice title={attention[0].title} body={attention[0].body} onPress={onAlerts} fs={fs} />
      ) : (
        <Text style={{ marginTop: 10, fontFamily: Fonts.medium, fontSize: fs(14), color: Colors.muted }}>
          Nothing needs you right now.
        </Text>
      )}
    </View>
  );
}

function Stat({
  label,
  value,
  onPress,
  fs,
}: {
  label: string;
  value: string;
  onPress: () => void;
  fs: (n: number) => number;
}) {
  return (
    <Pressable onPress={onPress} style={{ flex: 1, backgroundColor: Colors.white, borderRadius: 22, padding: 16 }}>
      <Text style={{ fontFamily: Fonts.medium, fontSize: fs(13), color: Colors.muted }}>{label}</Text>
      <Text style={{ marginTop: 6, fontFamily: Fonts.extrabold, fontSize: fs(28), color: Colors.navy }}>{value}</Text>
      <Text style={{ marginTop: 2, fontFamily: Fonts.medium, fontSize: fs(12), color: Colors.mutedLight }}>Selected date</Text>
    </Pressable>
  );
}

function Notice({
  title,
  body,
  onPress,
  fs,
}: {
  title: string;
  body: string;
  onPress: () => void;
  fs: (n: number) => number;
}) {
  return (
    <Pressable
      onPress={onPress}
      style={{ marginTop: 10, backgroundColor: Colors.orangeSoft, borderRadius: 18, padding: 14 }}
    >
      <Text style={{ fontFamily: Fonts.bold, fontSize: fs(14), color: Colors.orangeDeep }}>{title}</Text>
      <Text style={{ marginTop: 4, fontFamily: Fonts.medium, fontSize: fs(13), color: Colors.navy }}>{body}</Text>
    </Pressable>
  );
}

function Empty({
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
    <View style={{ marginTop: 24 }}>
      <Text style={{ fontFamily: Fonts.bold, fontSize: 18, color: Colors.navy }}>{title}</Text>
      <Text style={{ marginTop: 6, fontFamily: Fonts.medium, fontSize: 14, color: Colors.muted }}>{body}</Text>
      {action && onAction ? (
        <Pressable onPress={onAction} style={{ marginTop: 10 }}>
          <Text style={{ fontFamily: Fonts.bold, color: Colors.purple }}>{action}</Text>
        </Pressable>
      ) : null}
    </View>
  );
}

function ownerInitials(name: string) {
  const parts = name.trim().split(/\s+/).filter(Boolean);
  if (parts.length === 0) return '';
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
  return `${parts[0][0] || ''}${parts[parts.length - 1][0] || ''}`.toUpperCase();
}

function wholeMoney(value: number) {
  return new Intl.NumberFormat('en-US', {
    style: 'currency',
    currency: 'USD',
    maximumFractionDigits: 0,
  }).format(value);
}
