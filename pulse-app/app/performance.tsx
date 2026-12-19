import { useQuery } from '@tanstack/react-query';
import { Pressable, RefreshControl, ScrollView, Text, View } from 'react-native';

import { RevenueChart } from '@/components/pulse/RevenueChart';
import { SkeletonBlock } from '@/components/pulse/SkeletonBlock';
import { getPulseDashboard } from '@/data/repositories/metricsRepository';
import { useAuth } from '@/lib/auth';
import { formatMoney } from '@/lib/format';
import { hapticLight } from '@/lib/haptics';
import { Colors, Fonts } from '@/lib/theme';
import { useDateRangeStore } from '@/stores/dateRangeStore';

export default function PerformanceScreen() {
  const { selectedOrg } = useAuth();
  const preset = useDateRangeStore((s) => s.preset);
  const customStart = useDateRangeStore((s) => s.customStart);
  const customEnd = useDateRangeStore((s) => s.customEnd);
  const dash = useQuery({
    queryKey: ['pulse-performance', selectedOrg?.id, preset, customStart, customEnd],
    queryFn: () => getPulseDashboard('all', preset),
    enabled: Boolean(selectedOrg?.id),
  });
  const overview = dash.data?.overview;
  const series = overview?.series ?? [];
  const latest = series.length ? series[series.length - 1].value : null;
  const summary =
    series.length === 0
      ? 'No monthly performance series.'
      : `Monthly operating profit for ${series.length} months. Latest month ${latest == null ? 'unavailable' : formatMoney(latest)}. These are monthly totals, not a daily trend.`;

  return (
    <ScrollView
      style={{ flex: 1, backgroundColor: Colors.canvas }}
      contentContainerStyle={{ padding: 16, paddingBottom: 40, gap: 14 }}
      refreshControl={
        <RefreshControl
          refreshing={dash.isFetching && !dash.isLoading}
          onRefresh={() => {
            void hapticLight();
            void dash.refetch();
          }}
          tintColor={Colors.purple}
        />
      }
    >
      <Text style={{ fontFamily: Fonts.extrabold, fontSize: 32, color: Colors.navy, letterSpacing: -0.6 }}>
        Performance
      </Text>
      <Text style={{ fontFamily: Fonts.medium, fontSize: 14, color: Colors.muted }}>
        Monthly operating profit, targets, and offices. Not a daily trend.
      </Text>

      {dash.isError ? (
        <Pressable accessibilityRole="button" onPress={() => void dash.refetch()} style={{ minHeight: 44 }}>
          <Text style={{ fontFamily: Fonts.semibold, color: Colors.danger }}>
            {(dash.error as Error)?.message || 'Could not load performance. Tap to retry.'}
          </Text>
        </Pressable>
      ) : dash.isLoading || !overview ? (
        <SkeletonBlock height={220} />
      ) : series.length === 0 ? (
        <Text style={{ fontFamily: Fonts.medium, color: Colors.muted }}>No monthly series for this office.</Text>
      ) : (
        <View accessibilityRole="summary" accessibilityLabel={summary}>
          <RevenueChart data={series} title="Operating profit" caption="Last 12 months · monthly, not daily" />
        </View>
      )}

      <Text style={{ fontFamily: Fonts.extrabold, fontSize: 20, color: Colors.navy }}>Targets</Text>
      {(dash.data?.targets ?? []).length === 0 ? (
        <Text style={{ fontFamily: Fonts.medium, color: Colors.muted }}>No targets are set.</Text>
      ) : (
        dash.data?.targets.map((target) => (
          <View key={`${target.period}-${target.type}`} style={card}>
            <Text style={{ fontFamily: Fonts.bold, fontSize: 15, color: Colors.navy }}>
              {target.period} · {target.type.replace('_', ' ')}
            </Text>
            <Text style={{ marginTop: 4, fontFamily: Fonts.medium, fontSize: 13, color: Colors.muted }}>
              {formatMoney(target.actual_amount)} of {formatMoney(target.target_amount)} · {target.run_rate_label}
            </Text>
          </View>
        ))
      )}

      <Text style={{ fontFamily: Fonts.extrabold, fontSize: 20, color: Colors.navy }}>Offices</Text>
      {(dash.data?.space_summaries ?? []).length === 0 ? (
        <Text style={{ fontFamily: Fonts.medium, color: Colors.muted }}>No office comparison in this range.</Text>
      ) : (
        dash.data?.space_summaries.map((space) => (
          <View key={space.space_id} style={card}>
            <Text style={{ fontFamily: Fonts.bold, fontSize: 15, color: Colors.navy }}>{space.name}</Text>
            <Text style={{ marginTop: 4, fontFamily: Fonts.medium, fontSize: 13, color: Colors.muted }}>
              Profit {formatMoney(space.profit)}
              {space.location ? ` · ${space.location}` : ''}
            </Text>
          </View>
        ))
      )}
    </ScrollView>
  );
}

const card = {
  backgroundColor: Colors.white,
  borderRadius: 18,
  padding: 14,
} as const;
