import React, { useEffect, useState } from "react";
import { ActivityIndicator, Modal, Pressable, Text, TouchableOpacity, View } from "react-native";
import { Ionicons } from "@expo/vector-icons";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { colors, radius, spacing, typography } from "@/src/theme";
import { useThemedStyles, type ThemePalette } from "@/src/hooks/useThemedStyles";

type Props = {
  visible: boolean;
  name: string;
  /** Short list of what archiving hides, e.g. "the roster, attendance and texts". */
  hidesFrom: string;
  onClose: () => void;
  onConfirm: (keepBalance: boolean) => Promise<void> | void;
};

/** Bottom sheet that archives a person and asks what to do with their unpaid balance. */
export default function ArchiveSheet({ visible, name, hidesFrom, onClose, onConfirm }: Props) {
  const styles = useThemedStyles(makeStyles);
  const insets = useSafeAreaInsets();
  const [keep, setKeep] = useState(true);
  const [busy, setBusy] = useState(false);

  useEffect(() => { if (visible) { setKeep(true); setBusy(false); } }, [visible]);

  const confirm = async () => {
    setBusy(true);
    try { await onConfirm(keep); } finally { setBusy(false); }
  };

  const Option = ({ value, title, sub, testID }: { value: boolean; title: string; sub: string; testID: string }) => (
    <TouchableOpacity style={[styles.option, keep === value && styles.optionActive]} onPress={() => setKeep(value)} testID={testID} accessibilityRole="radio" accessibilityState={{ checked: keep === value }}>
      <Ionicons name={keep === value ? "radio-button-on" : "radio-button-off"} size={20} color={keep === value ? colors.accent : colors.textTertiary} />
      <View style={{ flex: 1 }}>
        <Text style={styles.optionTitle}>{title}</Text>
        <Text style={styles.optionSub}>{sub}</Text>
      </View>
    </TouchableOpacity>
  );

  return (
    <Modal visible={visible} transparent animationType="slide" onRequestClose={onClose}>
      <Pressable style={styles.backdrop} onPress={onClose} />
      <View style={[styles.sheet, { paddingBottom: insets.bottom + spacing.lg }]} testID="archive-sheet">
        <View style={styles.grabber} />
        <Text style={styles.title}>Archive {name}?</Text>
        <Text style={styles.body}>
          They&apos;ll be hidden from {hidesFrom}. All of their history is kept, and you can restore them anytime from the Archived list.
        </Text>
        <Text style={styles.label}>Their unpaid balance</Text>
        <Option value={true} title="Keep it on the books" sub="Still counts toward money owed, shown with an Archived label" testID="archive-keep-balance" />
        <Option value={false} title="Leave it out of totals" sub="History stays, but it no longer counts as owed" testID="archive-exclude-balance" />
        <View style={styles.row}>
          <TouchableOpacity style={styles.cancel} onPress={onClose} testID="archive-cancel">
            <Text style={styles.cancelText}>Cancel</Text>
          </TouchableOpacity>
          <TouchableOpacity style={styles.confirm} onPress={confirm} disabled={busy} testID="archive-confirm">
            {busy ? <ActivityIndicator color="white" /> : <Text style={styles.confirmText}>Archive</Text>}
          </TouchableOpacity>
        </View>
      </View>
    </Modal>
  );
}

const makeStyles = (c: ThemePalette) => ({
  backdrop: { flex: 1, backgroundColor: "rgba(0,0,0,0.4)" },
  sheet: { backgroundColor: c.card, borderTopLeftRadius: radius.xl, borderTopRightRadius: radius.xl, padding: spacing.lg },
  grabber: { alignSelf: "center" as const, width: 40, height: 4, borderRadius: 2, backgroundColor: c.border, marginBottom: spacing.md },
  title: { ...typography.h2, color: c.textPrimary },
  body: { ...typography.body, color: c.textSecondary, marginTop: spacing.sm },
  label: { ...typography.caption, color: c.textSecondary, fontWeight: "700" as const, marginTop: spacing.lg, marginBottom: spacing.sm },
  option: { flexDirection: "row" as const, gap: spacing.md, alignItems: "flex-start" as const, padding: spacing.md, borderRadius: radius.md, borderWidth: 1, borderColor: c.border, marginBottom: spacing.sm, minHeight: 48 },
  optionActive: { borderColor: c.accent, backgroundColor: c.accentSubtle },
  optionTitle: { ...typography.body, color: c.textPrimary, fontWeight: "700" as const },
  optionSub: { ...typography.caption, color: c.textSecondary, marginTop: 2 },
  row: { flexDirection: "row" as const, gap: spacing.md, marginTop: spacing.lg },
  cancel: { flex: 1, minHeight: 48, borderRadius: radius.md, borderWidth: 1, borderColor: c.border, alignItems: "center" as const, justifyContent: "center" as const },
  cancelText: { color: c.textPrimary, fontWeight: "700" as const },
  confirm: { flex: 1, minHeight: 48, borderRadius: radius.md, backgroundColor: c.accent, alignItems: "center" as const, justifyContent: "center" as const },
  confirmText: { color: "white", fontWeight: "700" as const },
});
