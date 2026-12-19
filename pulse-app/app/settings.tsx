import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useState, type ReactNode } from 'react';
import { ActivityIndicator, Pressable, ScrollView, Switch, Text, TextInput, View } from 'react-native';
import { useRouter } from 'expo-router';

import { getExpenseWatch, updateExpenseWatch } from '@/data/repositories/leaderboardRepository';
import { useAuth } from '@/lib/auth';
import {
  authenticateWithBiometrics,
  getBiometricCapability,
  isBiometricLockEnabled,
  setBiometricLockEnabled,
} from '@/lib/biometrics';
import { crmHomeUrl, openCrmUrl } from '@/lib/crmLinks';
import { hapticSelection } from '@/lib/haptics';
import { isDailySnapshotEnabled, registerActivityPush, setDailySnapshotEnabled } from '@/lib/notifications';
import { Colors, Fonts } from '@/lib/theme';

export default function SettingsScreen() {
  const router = useRouter();
  const { user, logout, selectedOrg } = useAuth();
  const [loading, setLoading] = useState(true);
  const [enabled, setEnabled] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const [bioLoading, setBioLoading] = useState(true);
  const [bioEnabled, setBioEnabled] = useState(false);
  const [bioBusy, setBioBusy] = useState(false);
  const [bioMessage, setBioMessage] = useState('');
  const [bioLabel, setBioLabel] = useState('Biometrics');
  const [bioAvailable, setBioAvailable] = useState(false);
  const [pushBusy, setPushBusy] = useState(false);
  const [pushMessage, setPushMessage] = useState('');
  const queryClient = useQueryClient();
  const watchQuery = useQuery({
    queryKey: ['pulse-expense-watch', selectedOrg?.id],
    queryFn: () => getExpenseWatch(),
    enabled: Boolean(selectedOrg?.id),
  });
  const [watchEnabled, setWatchEnabled] = useState(true);
  const [watchLimit, setWatchLimit] = useState('');
  const [watchPercent, setWatchPercent] = useState('');
  const [watchSaving, setWatchSaving] = useState(false);
  const [watchMessage, setWatchMessage] = useState('');
  const watchSettings = watchQuery.data?.settings;

  useEffect(() => {
    if (!watchSettings) return;
    setWatchEnabled(watchSettings.enabled);
    setWatchLimit(String(watchSettings.single_expense_limit));
    setWatchPercent(String(watchSettings.category_jump_percent));
  }, [watchSettings]);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      const [on, bioOn, capability] = await Promise.all([
        isDailySnapshotEnabled(),
        isBiometricLockEnabled(),
        getBiometricCapability(),
      ]);
      if (cancelled) return;
      setEnabled(on);
      setBioEnabled(bioOn);
      setBioLabel(capability.label);
      setBioAvailable(capability.hardware && capability.enrolled);
      setLoading(false);
      setBioLoading(false);
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  async function onToggle(next: boolean) {
    setBusy(true);
    setMessage('');
    try {
      const result = await setDailySnapshotEnabled(next);
      if (!result.ok) {
        setEnabled(false);
        setMessage(result.message || 'Could not enable notifications.');
        return;
      }
      setEnabled(next);
      setMessage(
        result.message ||
          (next
            ? 'Daily reminder enabled for 6:00 PM. Push token registered when available.'
            : 'Daily reminder turned off.'),
      );
    } catch (err: any) {
      setMessage(err?.message || 'Could not update notification preference.');
      setEnabled(!next);
    } finally {
      setBusy(false);
    }
  }

  async function onSaveWatch() {
    await hapticSelection();
    const limit = Number(watchLimit.replace(/[$,\s]/g, ''));
    const percent = Number(watchPercent.replace(/[%\s]/g, ''));
    if (!Number.isFinite(limit) || limit < 0 || !Number.isFinite(percent) || percent < 0 || percent > 1000) {
      setWatchMessage('Enter a dollar amount of 0 or more and a percent between 0 and 1000.');
      return;
    }
    setWatchSaving(true);
    setWatchMessage('');
    try {
      const saved = await updateExpenseWatch({
        enabled: watchEnabled,
        single_expense_limit: limit,
        category_jump_percent: percent,
      });
      queryClient.setQueryData(['pulse-expense-watch', selectedOrg?.id], saved);
      setWatchMessage('Expense alerts saved.');
    } catch (err: any) {
      setWatchMessage(err?.message || 'Could not save expense alerts.');
    } finally {
      setWatchSaving(false);
    }
  }

  async function onRegisterAlerts() {
    await hapticSelection();
    setPushBusy(true);
    setPushMessage('');
    try {
      const result = await registerActivityPush();
      setPushMessage(result.message);
    } finally {
      setPushBusy(false);
    }
  }

  async function onToggleBiometrics(next: boolean) {
    setBioBusy(true);
    setBioMessage('');
    try {
      if (next) {
        const auth = await authenticateWithBiometrics(`Enable ${bioLabel} lock for Pulse`);
        if (!auth.ok) {
          setBioEnabled(false);
          setBioMessage(auth.message);
          return;
        }
        await setBiometricLockEnabled(true);
        setBioEnabled(true);
        setBioMessage(`${bioLabel} lock enabled. Pulse will ask after 30 seconds in the background.`);
        return;
      }
      await setBiometricLockEnabled(false);
      setBioEnabled(false);
      setBioMessage(`${bioLabel} lock turned off.`);
    } catch (err: any) {
      setBioMessage(err?.message || 'Could not update biometric preference.');
      setBioEnabled(!next);
    } finally {
      setBioBusy(false);
    }
  }

  async function onSignOut() {
    await hapticSelection();
    await logout();
    router.replace('/login');
  }

  const initials = ownerInitials(user?.full_name || user?.username || '');
  const officeLine = [selectedOrg?.name, selectedOrg?.city].filter(Boolean).join(' · ');

  return (
    <ScrollView
      keyboardShouldPersistTaps="handled"
      style={{ flex: 1, backgroundColor: Colors.canvas }}
      contentContainerStyle={{ padding: 16, paddingBottom: 48 }}
    >
      <Pressable accessibilityLabel="Back" onPress={() => router.back()} style={{ alignSelf: 'flex-start', backgroundColor: Colors.purpleSoft, borderRadius: 999, paddingHorizontal: 12, minHeight: 36, justifyContent: 'center' }}>
        <Text style={{ fontFamily: Fonts.semibold, fontSize: 13, color: Colors.purple }}>{'‹  Back'}</Text>
      </Pressable>
      <Text style={{ marginTop: 16, fontFamily: Fonts.extrabold, fontSize: 32, color: Colors.navy, letterSpacing: -0.6 }}>
        Profile & settings
      </Text>
      <Text style={{ marginTop: 4, fontFamily: Fonts.medium, fontSize: 14, color: Colors.muted }}>
        Your account, security, and notification preferences
      </Text>

      <View style={card}>
        <View style={{ flexDirection: 'row', alignItems: 'center', gap: 12 }}>
          <View style={{ width: 44, height: 44, borderRadius: 22, backgroundColor: Colors.purpleSoft, alignItems: 'center', justifyContent: 'center' }}>
            <Text style={{ fontFamily: Fonts.bold, color: Colors.purple }}>{initials}</Text>
          </View>
          <View style={{ flex: 1 }}>
            <Text style={{ fontFamily: Fonts.extrabold, fontSize: 18, color: Colors.navy }}>Owner account</Text>
            <Text style={{ marginTop: 2, fontFamily: Fonts.medium, fontSize: 13, color: Colors.muted }}>{officeLine || user?.email || ''}</Text>
          </View>
        </View>
        <Pressable onPress={() => { void hapticSelection(); void openCrmUrl(crmHomeUrl()); }} style={{ marginTop: 14, paddingTop: 14, borderTopWidth: 1, borderTopColor: Colors.border, flexDirection: 'row', alignItems: 'center' }}>
          <View style={{ flex: 1 }}>
            <Text style={{ fontFamily: Fonts.bold, fontSize: 15, color: Colors.navy }}>Open RegiManager</Text>
            <Text style={{ marginTop: 2, fontFamily: Fonts.medium, fontSize: 13, color: Colors.muted }}>Manage account and permissions</Text>
          </View>
          <Text style={{ fontFamily: Fonts.bold, color: Colors.muted }}>{'>'}</Text>
        </Pressable>
      </View>

      <View style={[card, { marginTop: 12 }]}>
        <SettingRow label="Biometric lock" hint="Require device authentication" control={bioLoading ? <ActivityIndicator color={Colors.purple} /> : <Switch value={bioEnabled} onValueChange={(v) => void onToggleBiometrics(v)} disabled={bioBusy || !bioAvailable} trackColor={{ true: Colors.purple, false: Colors.border }} />} />
        <SettingRow label="Push notifications" hint="Daily snapshot and activity" control={loading ? <ActivityIndicator color={Colors.purple} /> : <Switch value={enabled} onValueChange={(v) => void onToggle(v)} disabled={busy} trackColor={{ true: Colors.purple, false: Colors.border }} />} />
        <SettingRow label="Expense watch" hint="Alert when spending crosses limits" control={<Switch value={watchEnabled} onValueChange={setWatchEnabled} trackColor={{ true: Colors.purple, false: Colors.border }} />} last />
      </View>
      {bioMessage || message || pushMessage ? (
        <Text style={{ marginTop: 8, fontFamily: Fonts.medium, fontSize: 12, color: Colors.muted }}>{bioMessage || message || pushMessage}</Text>
      ) : null}

      <View style={[card, { marginTop: 12 }]}>
        <ValueRow label="Single expense limit" value={watchLimit ? `$${watchLimit}` : ''} onChangeText={setWatchLimit} />
        <ValueRow label="Category increase" value={watchPercent} suffix="%" onChangeText={setWatchPercent} last />
      </View>
      <Pressable onPress={() => void onSaveWatch()} disabled={watchSaving} style={{ marginTop: 14, minHeight: 52, borderRadius: 16, backgroundColor: Colors.purple, alignItems: 'center', justifyContent: 'center' }}>
        {watchSaving ? <ActivityIndicator color={Colors.white} /> : <Text style={{ fontFamily: Fonts.bold, fontSize: 16, color: Colors.white }}>Save alert settings</Text>}
      </Pressable>
      {watchMessage ? <Text style={{ marginTop: 8, fontFamily: Fonts.medium, fontSize: 12, color: Colors.muted }}>{watchMessage}</Text> : null}
      <Pressable onPress={() => void onSignOut()} style={{ marginTop: 16, minHeight: 44, justifyContent: 'center' }}>
        <Text style={{ fontFamily: Fonts.semibold, fontSize: 15, color: Colors.danger }}>Sign out</Text>
      </Pressable>
    </ScrollView>
  );
}

const card = { marginTop: 16, backgroundColor: Colors.white, borderRadius: 22, padding: 16 } as const;

function ownerInitials(name: string) {
  const parts = name.trim().split(/\s+/).filter(Boolean);
  if (!parts.length) return '';
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
  return `${parts[0][0] || ''}${parts[parts.length - 1][0] || ''}`.toUpperCase();
}

function SettingRow({ label, hint, control, last }: { label: string; hint: string; control: ReactNode; last?: boolean }) {
  return (
    <View style={{ flexDirection: 'row', alignItems: 'center', gap: 12, paddingVertical: 12, borderBottomWidth: last ? 0 : 1, borderBottomColor: Colors.border }}>
      <View style={{ flex: 1 }}>
        <Text style={{ fontFamily: Fonts.bold, fontSize: 15, color: Colors.navy }}>{label}</Text>
        <Text style={{ marginTop: 2, fontFamily: Fonts.medium, fontSize: 13, color: Colors.muted }}>{hint}</Text>
      </View>
      {control}
    </View>
  );
}

function ValueRow({ label, value, suffix, onChangeText, last }: { label: string; value: string; suffix?: string; onChangeText: (value: string) => void; last?: boolean }) {
  return (
    <View style={{ flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', paddingVertical: 12, borderBottomWidth: last ? 0 : 1, borderBottomColor: Colors.border }}>
      <Text style={{ fontFamily: Fonts.medium, fontSize: 15, color: Colors.navy }}>{label}</Text>
      <TextInput value={value} onChangeText={onChangeText} keyboardType="decimal-pad" style={{ minWidth: 72, textAlign: 'right', fontFamily: Fonts.bold, fontSize: 15, color: Colors.navy }} placeholder={suffix || ''} placeholderTextColor={Colors.mutedLight} />
    </View>
  );
}
