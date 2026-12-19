import { Platform } from 'react-native';
import DateTimePicker, {
  type DateTimePickerEvent,
} from '@react-native-community/datetimepicker';
import { useState } from 'react';
import { Modal, Pressable, ScrollView, Text, View } from 'react-native';

import { formatRangeChipLabel, isoLocal, parseIsoLocal } from '@/lib/dateRange';
import { hapticSelection } from '@/lib/haptics';
import { Colors, Fonts } from '@/lib/theme';
import type { DateRangePreset } from '@/types/models';

const OPTIONS: Array<{ id: DateRangePreset; label: string }> = [
  { id: 'today', label: 'Today' },
  { id: 'yesterday', label: 'Yesterday' },
  { id: 'week', label: 'Week' },
  { id: 'month', label: 'Month' },
];

type Props = {
  value: DateRangePreset;
  customStart?: string | null;
  customEnd?: string | null;
  onChange: (preset: DateRangePreset) => void;
  onCustomRange: (start: string, end: string) => void;
};

export function DateRangeSelector({
  value,
  customStart,
  customEnd,
  onChange,
  onCustomRange,
}: Props) {
  const [sheetOpen, setSheetOpen] = useState(false);
  const [draftStart, setDraftStart] = useState(() => customStart || isoLocal(new Date()));
  const [draftEnd, setDraftEnd] = useState(() => customEnd || isoLocal(new Date()));
  const [picking, setPicking] = useState<'start' | 'end' | null>(null);

  const customActive = value === 'custom';
  const customLabel = formatRangeChipLabel(customStart ?? null, customEnd ?? null);

  function openCustom() {
    const today = isoLocal(new Date());
    setDraftStart(customStart || today);
    setDraftEnd(customEnd || today);
    setSheetOpen(true);
  }

  function applyCustom() {
    const from = draftStart <= draftEnd ? draftStart : draftEnd;
    const to = draftStart <= draftEnd ? draftEnd : draftStart;
    onCustomRange(from, to);
    setSheetOpen(false);
    setPicking(null);
  }

  function onPickerChange(event: DateTimePickerEvent, date?: Date) {
    if (Platform.OS === 'android') {
      setPicking(null);
      if (event.type !== 'set' || !date) return;
    }
    if (!date || !picking) return;
    const next = isoLocal(date);
    if (picking === 'start') setDraftStart(next);
    else setDraftEnd(next);
  }

  return (
    <>
      <ScrollView horizontal showsHorizontalScrollIndicator={false} style={{ flexGrow: 0 }}>
        <View style={{ flexDirection: 'row', gap: 8 }}>
          {OPTIONS.map((opt) => {
            const active = opt.id === value;
            return (
              <Pressable
                key={opt.id}
                onPress={async () => {
                  await hapticSelection();
                  onChange(opt.id);
                }}
                style={{
                  borderRadius: 999,
                  paddingHorizontal: 14,
                  minHeight: 44,
                  justifyContent: 'center',
                  paddingVertical: 8,
                  backgroundColor: active ? Colors.purpleDeep : Colors.white,
                }}
              >
                <Text
                  style={{
                    fontFamily: Fonts.semibold,
                    fontSize: 13,
                    color: active ? Colors.white : Colors.navy,
                  }}
                >
                  {opt.label}
                </Text>
              </Pressable>
            );
          })}
          <Pressable
            onPress={async () => {
              await hapticSelection();
              openCustom();
            }}
            style={{
              borderRadius: 999,
              paddingHorizontal: 14,
              minHeight: 44,
              justifyContent: 'center',
              paddingVertical: 8,
              backgroundColor: customActive || value === 'ytd' ? Colors.purpleDeep : Colors.purpleSoft,
            }}
          >
            <Text
              style={{
                fontFamily: Fonts.semibold,
                fontSize: 13,
                color: customActive || value === 'ytd' ? Colors.white : Colors.purple,
              }}
            >
              {customActive ? customLabel : value === 'ytd' ? 'Year' : 'More'}
            </Text>
          </Pressable>
        </View>
      </ScrollView>

      <Modal visible={sheetOpen} transparent animationType="fade" onRequestClose={() => setSheetOpen(false)}>
        <Pressable
          style={{ flex: 1, backgroundColor: 'rgba(11,61,58,0.45)', justifyContent: 'flex-end' }}
          onPress={() => setSheetOpen(false)}
        >
          <Pressable
            onPress={() => undefined}
            style={{
              backgroundColor: Colors.white,
              borderTopLeftRadius: 20,
              borderTopRightRadius: 20,
              padding: 20,
              gap: 14,
            }}
          >
            <Pressable
              onPress={() => {
                void hapticSelection();
                onChange('ytd');
                setSheetOpen(false);
              }}
              style={{
                alignItems: 'center',
                borderRadius: 14,
                paddingVertical: 12,
                backgroundColor: Colors.purpleSoft,
              }}
            >
              <Text style={{ fontFamily: Fonts.semibold, fontSize: 14, color: Colors.purple }}>This year</Text>
            </Pressable>
            <Text style={{ fontFamily: Fonts.bold, fontSize: 18, color: Colors.navy }}>
              Custom range
            </Text>
            <Text style={{ fontFamily: Fonts.medium, fontSize: 13, color: Colors.muted }}>
              Pick a from and to date to load that exact window across Pulse.
            </Text>

            <View style={{ flexDirection: 'row', gap: 10 }}>
              <Pressable
                onPress={() => setPicking('start')}
                style={{
                  flex: 1,
                  borderRadius: 14,
                  borderWidth: 1,
                  borderColor: picking === 'start' ? Colors.teal : Colors.border,
                  backgroundColor: Colors.cream,
                  padding: 12,
                }}
              >
                <Text style={{ fontFamily: Fonts.bold, fontSize: 11, color: Colors.tealDeep }}>
                  FROM
                </Text>
                <Text style={{ marginTop: 4, fontFamily: Fonts.extrabold, fontSize: 16, color: Colors.navy }}>
                  {draftStart}
                </Text>
              </Pressable>
              <Pressable
                onPress={() => setPicking('end')}
                style={{
                  flex: 1,
                  borderRadius: 14,
                  borderWidth: 1,
                  borderColor: picking === 'end' ? Colors.teal : Colors.border,
                  backgroundColor: Colors.cream,
                  padding: 12,
                }}
              >
                <Text style={{ fontFamily: Fonts.bold, fontSize: 11, color: Colors.tealDeep }}>
                  TO
                </Text>
                <Text style={{ marginTop: 4, fontFamily: Fonts.extrabold, fontSize: 16, color: Colors.navy }}>
                  {draftEnd}
                </Text>
              </Pressable>
            </View>

            {picking ? (
              <DateTimePicker
                value={parseIsoLocal(picking === 'start' ? draftStart : draftEnd)}
                mode="date"
                display={Platform.OS === 'ios' ? 'spinner' : 'default'}
                onChange={onPickerChange}
                maximumDate={new Date()}
              />
            ) : null}

            <View style={{ flexDirection: 'row', gap: 10, marginTop: 4 }}>
              <Pressable
                onPress={() => {
                  setSheetOpen(false);
                  setPicking(null);
                }}
                style={{
                  flex: 1,
                  alignItems: 'center',
                  borderRadius: 12,
                  paddingVertical: 12,
                  borderWidth: 1,
                  borderColor: Colors.border,
                }}
              >
                <Text style={{ fontFamily: Fonts.bold, fontSize: 14, color: Colors.navy }}>Cancel</Text>
              </Pressable>
              <Pressable
                onPress={() => {
                  void hapticSelection();
                  applyCustom();
                }}
                style={{
                  flex: 1,
                  alignItems: 'center',
                  borderRadius: 12,
                  paddingVertical: 12,
                  backgroundColor: Colors.teal,
                }}
              >
                <Text style={{ fontFamily: Fonts.bold, fontSize: 14, color: Colors.white }}>Apply</Text>
              </Pressable>
            </View>
          </Pressable>
        </Pressable>
      </Modal>
      <Text
        accessibilityLabel={`Reporting in New York time. ${periodCaption(value, customLabel)}`}
        style={{ marginTop: 8, fontFamily: Fonts.medium, fontSize: 12, color: Colors.muted }}
      >
        New York time · {periodCaption(value, customLabel)}
      </Text>
    </>
  );
}

function periodCaption(value: DateRangePreset, customLabel: string) {
  if (value === 'today') return 'Today';
  if (value === 'yesterday') return 'Yesterday';
  if (value === 'week') return 'This week';
  if (value === 'month') return 'This month';
  if (value === 'ytd') return 'Year to date';
  return customLabel || 'Custom range';
}
