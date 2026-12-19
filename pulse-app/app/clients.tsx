import { useQuery } from '@tanstack/react-query';
import { useRouter } from 'expo-router';
import { useEffect, useState } from 'react';
import { ActivityIndicator, Pressable, ScrollView, Text, TextInput, View } from 'react-native';

import { fetchOwnerClients } from '@/lib/api';
import { hapticSelection } from '@/lib/haptics';
import { usePulseScale } from '@/lib/responsive';
import { Colors, Fonts } from '@/lib/theme';

type ClientCard = {
  id: number;
  name: string;
  office_name: string;
  phone: string;
  email: string;
};

export default function ClientsScreen() {
  const router = useRouter();
  const { fs } = usePulseScale();
  const [text, setText] = useState('');
  const [query, setQuery] = useState('');

  useEffect(() => {
    const timer = setTimeout(() => setQuery(text.trim()), 280);
    return () => clearTimeout(timer);
  }, [text]);

  const search = useQuery({
    queryKey: ['owner-clients', query],
    queryFn: () => fetchOwnerClients(query) as Promise<{ results: ClientCard[]; count: number }>,
    enabled: query.length >= 2,
  });

  const results = search.data?.results || [];
  const count = search.data?.count ?? results.length;

  return (
    <ScrollView
      style={{ flex: 1, backgroundColor: Colors.canvas }}
      contentContainerStyle={{ padding: 16, paddingBottom: 40 }}
      keyboardShouldPersistTaps="handled"
    >
      <Pressable
        accessibilityRole="button"
        accessibilityLabel="Back"
        onPress={() => router.back()}
        style={{ alignSelf: 'flex-start', backgroundColor: Colors.purpleSoft, borderRadius: 999, paddingHorizontal: 12, minHeight: 36, justifyContent: 'center' }}
      >
        <Text style={{ fontFamily: Fonts.semibold, fontSize: fs(13), color: Colors.purple }}>{'‹  Back'}</Text>
      </Pressable>

      <Text style={{ marginTop: 16, fontFamily: Fonts.extrabold, fontSize: fs(32), color: Colors.navy, letterSpacing: -0.6 }}>
        Client search
      </Text>
      <Text style={{ marginTop: 4, fontFamily: Fonts.medium, fontSize: fs(14), color: Colors.muted }}>
        Search by name or client ID across all offices.
      </Text>

      <View
        style={{
          marginTop: 16,
          flexDirection: 'row',
          alignItems: 'center',
          gap: 8,
          borderWidth: 1.5,
          borderColor: Colors.purple,
          borderRadius: 16,
          backgroundColor: Colors.white,
          paddingHorizontal: 14,
          minHeight: 52,
        }}
      >
        <Text style={{ fontFamily: Fonts.bold, color: Colors.purple, fontSize: 16 }}>⌕</Text>
        <TextInput
          autoFocus
          value={text}
          onChangeText={setText}
          placeholder="Name, phone, email, or client ID"
          placeholderTextColor={Colors.mutedLight}
          autoCapitalize="none"
          autoCorrect={false}
          style={{ flex: 1, fontFamily: Fonts.medium, fontSize: fs(16), color: Colors.navy, paddingVertical: 12 }}
        />
      </View>

      {query.length < 2 ? (
        <Text style={{ marginTop: 22, fontFamily: Fonts.medium, fontSize: fs(14), color: Colors.muted }}>
          Type at least two characters. Search covers every office you own.
        </Text>
      ) : search.isLoading ? (
        <ActivityIndicator style={{ marginTop: 28 }} color={Colors.purple} />
      ) : search.isError ? (
        <Pressable accessibilityRole="button" onPress={() => void search.refetch()} style={{ marginTop: 22, minHeight: 44 }}>
          <Text style={{ fontFamily: Fonts.semibold, fontSize: fs(15), color: Colors.danger }}>
            Search failed. Tap to try again.
          </Text>
        </Pressable>
      ) : (
        <View style={{ marginTop: 22 }}>
          <View style={{ flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center' }}>
            <Text style={{ fontFamily: Fonts.extrabold, fontSize: fs(18), color: Colors.navy }}>Search results</Text>
            <Text style={{ fontFamily: Fonts.medium, fontSize: fs(13), color: Colors.muted }}>
              {count} match{count === 1 ? '' : 'es'}
            </Text>
          </View>
          {results.length === 0 ? (
            <View style={{ marginTop: 12, backgroundColor: Colors.white, borderRadius: 20, padding: 18 }}>
              <Text style={{ fontFamily: Fonts.bold, fontSize: fs(16), color: Colors.navy }}>No clients match</Text>
              <Text style={{ marginTop: 4, fontFamily: Fonts.medium, fontSize: fs(13), color: Colors.muted }}>
                Try another name, phone, email, policy, or receipt.
              </Text>
            </View>
          ) : (
            results.map((item) => (
              <Pressable
                key={item.id}
                accessibilityRole="button"
                onPress={() => {
                  void hapticSelection();
                  router.push(`/client/${item.id}` as any);
                }}
                style={{
                  marginTop: 12,
                  backgroundColor: Colors.white,
                  borderRadius: 20,
                  padding: 16,
                  flexDirection: 'row',
                  alignItems: 'center',
                  gap: 12,
                }}
              >
                <View style={{ flex: 1 }}>
                  <Text style={{ fontFamily: Fonts.bold, fontSize: fs(16), color: Colors.navy }}>{item.name}</Text>
                  <Text style={{ marginTop: 4, fontFamily: Fonts.medium, fontSize: fs(13), color: Colors.muted }}>
                    Client #{item.id} · {item.office_name}
                  </Text>
                </View>
                <Text style={{ fontFamily: Fonts.semibold, fontSize: fs(14), color: Colors.purple }}>View {'>'}</Text>
              </Pressable>
            ))
          )}
        </View>
      )}
    </ScrollView>
  );
}
