import { useState } from 'react';
import {
  ActivityIndicator,
  KeyboardAvoidingView,
  Platform,
  Pressable,
  ScrollView,
  Text,
  TextInput,
  View,
} from 'react-native';
import { LinearGradient } from 'expo-linear-gradient';
import { Redirect } from 'expo-router';
import { useSafeAreaInsets } from 'react-native-safe-area-context';

import { ApiError } from '@/lib/api';
import { useAuth } from '@/lib/auth';
import { hapticMedium, hapticSuccess } from '@/lib/haptics';
import { Colors, Fonts } from '@/lib/theme';

export default function LoginScreen() {
  const insets = useSafeAreaInsets();
  const { token, login } = useAuth();
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);

  if (token) return <Redirect href="/(tabs)" />;

  async function onSubmit() {
    setError('');
    setLoading(true);
    await hapticMedium();
    try {
      await login(username, password);
      await hapticSuccess();
    } catch (err: any) {
      const raw = err instanceof ApiError ? err.message : err?.message || 'Login failed';
      if (typeof raw === 'string' && /invalid credentials/i.test(raw)) {
        setError(
          'Invalid credentials. Use your web CRM staff username/password (owner account), not the client Wallet login.',
        );
      } else {
        setError(raw);
      }
    } finally {
      setLoading(false);
    }
  }

  return (
    <KeyboardAvoidingView
      style={{ flex: 1, backgroundColor: Colors.cream }}
      behavior={Platform.OS === 'ios' ? 'padding' : undefined}
    >
      <LinearGradient colors={[Colors.cream, Colors.cream]} style={{ flex: 1 }}>
        <ScrollView
          contentContainerStyle={{
            flexGrow: 1,
            justifyContent: 'center',
            paddingHorizontal: 24,
            paddingTop: insets.top + 24,
            paddingBottom: insets.bottom + 28,
          }}
          keyboardShouldPersistTaps="handled"
        >
          <Text style={{ fontFamily: Fonts.extrabold, fontSize: 32, color: Colors.navy, letterSpacing: -0.6 }}>
            Welcome to Pulse
          </Text>
          <Text style={{ marginTop: 8, color: Colors.muted, fontFamily: Fonts.medium, fontSize: 15, lineHeight: 22 }}>
            Sign in with your organization owner account. Pulse is read-only.
          </Text>

          <View style={{ marginTop: 28, gap: 12 }}>
            <TextInput
              className="text-body"
              style={{
                color: Colors.navy,
                fontFamily: Fonts.medium,
                borderWidth: 1,
                borderColor: Colors.border,
                backgroundColor: Colors.white,
                borderRadius: 12,
                paddingHorizontal: 16,
                paddingVertical: 14,
              }}
              placeholder="Username or email"
              placeholderTextColor={Colors.mutedLight}
              autoCapitalize="none"
              autoCorrect={false}
              keyboardType="email-address"
              textContentType="username"
              value={username}
              onChangeText={setUsername}
            />
            <TextInput
              className="text-body"
              style={{
                color: Colors.navy,
                fontFamily: Fonts.medium,
                borderWidth: 1,
                borderColor: Colors.border,
                backgroundColor: Colors.white,
                borderRadius: 12,
                paddingHorizontal: 16,
                paddingVertical: 14,
              }}
              placeholder="Password"
              placeholderTextColor={Colors.mutedLight}
              secureTextEntry
              textContentType="password"
              value={password}
              onChangeText={setPassword}
            />
            {error ? (
              <Text style={{ fontFamily: Fonts.semibold, fontSize: 13, color: Colors.danger }}>{error}</Text>
            ) : null}
            <Pressable
              onPress={onSubmit}
              disabled={loading || !username || !password}
              className="mt-1 items-center rounded-2xl bg-teal py-4"
              android_ripple={{ color: 'rgba(0,0,0,0.12)' }}
              style={{ opacity: loading || !username || !password ? 0.6 : 1 }}
            >
              {loading ? (
                <ActivityIndicator color={Colors.white} />
              ) : (
                <Text className="text-body font-extrabold" style={{ color: Colors.white, fontFamily: Fonts.extrabold }}>Sign in</Text>
              )}
            </Pressable>
          </View>
        </ScrollView>
      </LinearGradient>
    </KeyboardAvoidingView>
  );
}
