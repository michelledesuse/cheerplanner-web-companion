import React, { useEffect, useState } from "react";
import { Text, View } from "react-native";
import { Ionicons } from "@expo/vector-icons";
import { useThemedStyles, type ThemePalette } from "@/src/hooks/useThemedStyles";
import { radius, spacing } from "@/src/theme";

/** Live date + time in the device's local time zone, e.g. "Wed, Jun 10 · 8:42 PM". */
export default function LiveClock({ testID = "live-clock" }: { testID?: string }) {
  const styles = useThemedStyles(makeStyles);
  const [now, setNow] = useState(() => new Date());

  useEffect(() => {
    // Tick at the start of each minute so the time flips on the dot.
    let interval: ReturnType<typeof setInterval> | undefined;
    const timeout = setTimeout(() => {
      setNow(new Date());
      interval = setInterval(() => setNow(new Date()), 60_000);
    }, 60_000 - (Date.now() % 60_000));
    return () => { clearTimeout(timeout); if (interval) clearInterval(interval); };
  }, []);

  const date = now.toLocaleDateString("en-US", { weekday: "short", month: "short", day: "numeric" });
  const time = now.toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit" });

  return (
    <View style={styles.pill} testID={testID}>
      <Ionicons name="time-outline" size={13} color={styles.text.color} />
      <Text style={styles.text} numberOfLines={1}>{date} · {time}</Text>
    </View>
  );
}

const makeStyles = (c: ThemePalette) => ({
  pill: {
    flexDirection: "row" as const, alignItems: "center" as const, alignSelf: "flex-start" as const,
    gap: 4, paddingHorizontal: spacing.sm, paddingVertical: 3,
    borderRadius: radius.pill, backgroundColor: c.accentSubtle,
  },
  text: { fontSize: 12, fontWeight: "600" as const, color: c.accent },
});
