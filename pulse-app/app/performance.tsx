import { useQuery } from '@tanstack/react-query';
import { useRouter } from 'expo-router';
import { Pressable, RefreshControl, ScrollView, Text, View } from 'react-native';

import { BackButton, screenContent, useScreenTop } from '@/components/pulse/ScreenChrome';
import { SkeletonBlock } from '@/components/pulse/SkeletonBlock';
import { getPulseDashboard } from '@/data/repositories/metricsRepository';
import { useAuth } from '@/lib/auth';
import { formatMoney } from '@/lib/format';
import { hapticLight } from '@/lib/haptics';
import { Colors, Fonts } from '@/lib/theme';
import { useDateRangeStore } from '@/stores/dateRangeStore';

const MONTHS = ['J', 'F', 'M', 'A', 'M', 'J', 'J', 'A', 'S', 'O', 'N', 'D'];

export default function PerformanceScreen() {
  const router = useRouter();
  const top = useScreenTop();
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
  const series = (overview?.series ?? []).slice(-12);
  const latest = series.length ? series[series.length - 1] : null;
  const previous = series.length > 1 ? series[series.length - 2] : null;
  const growth =
    latest && previous && previous.value !== 0 ? ((latest.value - previous.value) / Math.abs(previous.value)) * 100 : null;
  const latestDate = latest ? new Date(latest.timestamp) : null;
  const monthName = latestDate && !Number.isNaN(latestDate.getTime())
    ? latestDate.toLocaleDateString('en-US', { month: 'long', timeZone: 'America/New_York' })
    : 'This month';
  const year = latestDate && !Number.isNaN(latestDate.getTime())
    ? latestDate.toLocaleDateString('en-US', { year: 'numeric', timeZone: 'America/New_York' })
    : '';
  const maxBar = Math.max(1, ...series.map((point) => point.value));
  const target = (dash.data?.targets ?? []).find((row) => /month/i.test(row.period)) || dash.data?.targets?.[0];
  const targetPct = target && target.target_amount > 0 ? Math.round((target.actual_amount / target.target_amount) * 100) : 0;
  const dmv = overview?.dmv_net_profit ?? 0;
  const insurance = overview?.insurance_profit ?? 0;
  const lineTotal = Math.abs(dmv) + Math.abs(insurance);
  const summary = series.length
    ? `Monthly operating profit, ${series.length} months. Latest ${latest ? formatMoney(latest.value) : 'unavailable'}. These are monthly totals, not a daily trend.`
    : 'No monthly performance series.';

  return (
    <ScrollView
      style={{ flex: 1, backgroundColor: Colors.canvas }}
      contentContainerStyle={screenContent(top)}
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
      <BackButton onPress={() => router.back()} />
      <Text style={{ marginTop: 16, fontFamily: Fonts.extrabold, fontSize: 32, color: Colors.navy, letterSpacing: -0.6 }}>Performance</Text>
      <Text style={{ marginTop: 4, fontFamily: Fonts.medium, fontSize: 14, color: Colors.muted }}>Operating profit · DMV + insurance</Text>

      {dash.isError ? (
        <Pressable accessibilityRole="button" onPress={() => void dash.refetch()} style={{ marginTop: 16, minHeight: 44 }}>
          <Text style={{ fontFamily: Fonts.semibold, color: Colors.danger }}>
            {(dash.error as Error)?.message || 'Could not load performance. Tap to retry.'}
          </Text>
        </Pressable>
      ) : dash.isLoading || !overview ? (
        <View style={{ marginTop: 16 }}>
          <SkeletonBlock height={220} />
        </View>
      ) : (
        <View accessibilityRole="summary" accessibilityLabel={summary}>
          <View style={{ marginTop: 16, backgroundColor: Colors.hero, borderRadius: 22, padding: 16 }}>
            <View style={{ flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center' }}>
              <Text style={{ fontFamily: Fonts.medium, fontSize: 13, color: '#D9D4EA' }}>{monthName} operating profit</Text>
              {growth != null ? (
                <View style={{ backgroundColor: Colors.greenSoft, borderRadius: 999, paddingHorizontal: 8, paddingVertical: 4 }}>
                  <Text style={{ fontFamily: Fonts.bold, fontSize: 12, color: Colors.greenDeep }}>
                    {growth >= 0 ? '↑' : '↓'} {Math.abs(growth).toFixed(1)}%
                  </Text>
                </View>
              ) : null}
            </View>
            <Text style={{ marginTop: 8, fontFamily: Fonts.extrabold, fontSize: 34, color: Colors.white, letterSpacing: -1 }}>
              {formatMoney(latest?.value ?? overview.net_profit)}
            </Text>
            <Text style={{ marginTop: 6, fontFamily: Fonts.medium, fontSize: 12, color: '#C9C3DC' }}>
              Month-to-date · compared with prior period
            </Text>
          </View>

          <View style={{ marginTop: 12, backgroundColor: Colors.white, borderRadius: 22, padding: 16 }}>
            <View style={{ flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center' }}>
              <Text style={{ fontFamily: Fonts.extrabold, fontSize: 18, color: Colors.navy }}>12-month trend</Text>
              <Text style={{ fontFamily: Fonts.semibold, fontSize: 13, color: Colors.purple }}>{year}</Text>
            </View>
            <Text style={{ marginTop: 2, fontFamily: Fonts.medium, fontSize: 12, color: Colors.muted }}>Monthly operating profit · USD</Text>
            {series.length === 0 ? (
              <Text style={{ marginTop: 16, fontFamily: Fonts.medium, color: Colors.muted }}>No monthly series for this office.</Text>
            ) : (
              <View style={{ marginTop: 16, flexDirection: 'row', alignItems: 'flex-end', gap: 6, height: 120 }}>
                {series.map((point, i) => {
                  const height = Math.max(8, (point.value / maxBar) * 108);
                  const last = i === series.length - 1;
                  const letter = MONTHS[new Date(point.timestamp).getMonth()] || '';
                  return (
                    <View key={`${point.timestamp}-${i}`} style={{ flex: 1, alignItems: 'center' }}>
                      <View style={{ width: '70%', height, borderRadius: 6, backgroundColor: last ? Colors.purple : '#D7CEF8' }} />
                      <Text style={{ marginTop: 6, fontFamily: Fonts.medium, fontSize: 10, color: Colors.muted }}>{letter}</Text>
                    </View>
                  );
                })}
              </View>
            )}
            {latest && previous ? (
              <Text style={{ marginTop: 8, fontFamily: Fonts.medium, fontSize: 12, color: Colors.muted }}>
                {new Date(latest.timestamp).toLocaleDateString('en-US', { month: 'short', timeZone: 'America/New_York' })} {formatMoney(latest.value, true)}
                {'  ·  '}
                {new Date(previous.timestamp).toLocaleDateString('en-US', { month: 'short', timeZone: 'America/New_York' })} {formatMoney(previous.value, true)}
              </Text>
            ) : null}
          </View>

          <View style={{ marginTop: 12, backgroundColor: Colors.white, borderRadius: 22, padding: 16 }}>
            <View style={{ flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center' }}>
              <Text style={{ fontFamily: Fonts.extrabold, fontSize: 18, color: Colors.navy }}>Monthly target</Text>
              {target ? (
                <View style={{ backgroundColor: Colors.purpleSoft, borderRadius: 999, paddingHorizontal: 8, paddingVertical: 3 }}>
                  <Text style={{ fontFamily: Fonts.bold, fontSize: 12, color: Colors.purple }}>{targetPct}%</Text>
                </View>
              ) : null}
            </View>
            {target ? (
              <>
                <View style={{ marginTop: 12, height: 6, borderRadius: 99, backgroundColor: '#EEEAF6' }}>
                  <View style={{ width: `${Math.max(0, Math.min(100, targetPct))}%`, height: 6, borderRadius: 99, backgroundColor: Colors.purple }} />
                </View>
                <View style={{ marginTop: 8, flexDirection: 'row', justifyContent: 'space-between' }}>
                  <Text style={{ fontFamily: Fonts.medium, fontSize: 12, color: Colors.muted }}>{formatMoney(target.actual_amount, true)} actual</Text>
                  <Text style={{ fontFamily: Fonts.medium, fontSize: 12, color: Colors.muted }}>{formatMoney(target.target_amount, true)} target</Text>
                </View>
              </>
            ) : (
              <Text style={{ marginTop: 8, fontFamily: Fonts.medium, fontSize: 13, color: Colors.muted }}>No monthly target is set.</Text>
            )}
          </View>

          <View style={{ marginTop: 12, backgroundColor: Colors.white, borderRadius: 22, padding: 16 }}>
            <Text style={{ fontFamily: Fonts.extrabold, fontSize: 18, color: Colors.navy }}>By business line</Text>
            <Line label="DMV processing" value={dmv} color={Colors.purple} share={lineTotal > 0 ? Math.abs(dmv) / lineTotal : 0} />
            <Line label="Insurance profit" value={insurance} color="#C4B6F8" share={lineTotal > 0 ? Math.abs(insurance) / lineTotal : 0} />
          </View>
        </View>
      )}
    </ScrollView>
  );
}

function Line({ label, value, color, share }: { label: string; value: number; color: string; share: number }) {
  return (
    <View style={{ marginTop: 12 }}>
      <View style={{ flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center' }}>
        <View style={{ flexDirection: 'row', alignItems: 'center', gap: 8 }}>
          <View style={{ width: 8, height: 8, borderRadius: 4, backgroundColor: color }} />
          <Text style={{ fontFamily: Fonts.medium, fontSize: 14, color: Colors.navy }}>{label}</Text>
        </View>
        <Text style={{ fontFamily: Fonts.bold, fontSize: 14, color: Colors.navy }}>{formatMoney(value, true)}</Text>
      </View>
      <View style={{ marginTop: 8, height: 6, borderRadius: 99, backgroundColor: '#EEEAF6' }}>
        <View style={{ width: `${Math.max(4, Math.min(100, share * 100))}%`, height: 6, borderRadius: 99, backgroundColor: color }} />
      </View>
    </View>
  );
}
