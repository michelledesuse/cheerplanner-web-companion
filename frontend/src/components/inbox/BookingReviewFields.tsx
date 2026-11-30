import React from "react";
import { Text, TextInput, TouchableOpacity, View } from "react-native";
import { Ionicons } from "@expo/vector-icons";
import DateField from "@/src/components/DateField";
import TimeField from "@/src/components/TimeField";
import { colors, radius, spacing } from "@/src/theme";
import { useThemedStyles } from "@/src/hooks/useThemedStyles";

export type Leg = {
  direction: "outbound" | "return";
  airline: string; flight_number: string; confirmation: string;
  depart_airport: string; depart_time: string; arrive_airport: string; arrive_time: string;
  passengers?: string[];
};

const s = (v: any) => (v == null ? "" : String(v));

export const blankLeg = (direction: Leg["direction"], airline = "", confirmation = ""): Leg => ({
  direction, airline, flight_number: "", confirmation,
  depart_airport: "", depart_time: "", arrive_airport: "", arrive_time: "", passengers: [],
});

/** Editable review form state built from a parsed Smart Inbox booking. */
export function bookingFormFromDraft(d: any) {
  const type = d.type || "flight";
  let legs: Leg[] = (Array.isArray(d.segments) ? d.segments : []).map((g: any) => ({
    direction: g.direction === "return" ? "return" : "outbound",
    airline: s(g.airline), flight_number: s(g.flight_number), confirmation: s(g.confirmation),
    depart_airport: s(g.depart_airport), depart_time: s(g.depart_time),
    arrive_airport: s(g.arrive_airport), arrive_time: s(g.arrive_time),
    passengers: Array.isArray(g.passengers) ? g.passengers : [],
  }));
  if (!legs.length && type === "flight") {
    if (d.flight_number || d.depart_airport || d.depart_time) {
      legs.push({ ...blankLeg("outbound", s(d.provider), s(d.confirmation)), flight_number: s(d.flight_number),
        depart_airport: s(d.depart_airport), depart_time: s(d.depart_time),
        arrive_airport: s(d.arrive_airport), arrive_time: s(d.arrive_time) });
    }
    if (d.return_flight_number || d.return_depart_airport || d.return_depart_time) {
      legs.push({ ...blankLeg("return", s(d.return_airline || d.provider), s(d.return_confirmation || d.confirmation)),
        flight_number: s(d.return_flight_number), depart_airport: s(d.return_depart_airport),
        depart_time: s(d.return_depart_time), arrive_airport: s(d.return_arrive_airport), arrive_time: s(d.return_arrive_time) });
    }
    if (!legs.length) legs = [blankLeg("outbound", s(d.provider), s(d.confirmation))];
  }
  return {
    type, provider: s(d.provider), confirmation: s(d.confirmation),
    cost: d.cost != null ? String(d.cost) : "", notes: s(d.notes),
    address: s(d.address),
    check_in: s(d.check_in).slice(0, 10), check_in_time: s(d.check_in_time),
    check_out: s(d.check_out).slice(0, 10), check_out_time: s(d.check_out_time),
    pickup_location: s(d.pickup_location), pickup_at: s(d.pickup_at),
    dropoff_location: s(d.dropoff_location), dropoff_at: s(d.dropoff_at),
    legs,
  };
}

const orNull = (v: string) => (v && v.trim() ? v.trim() : null);

/** Booking payload for /inbox/drafts/{id}/confirm built from the edited form. */
export function bookingPayloadFromForm(form: any, draft: any, competitionId: string) {
  const b: any = { ...(draft || {}) };
  delete b.vendor;
  const costChanged = form.cost !== (draft?.cost != null ? String(draft.cost) : "");
  Object.assign(b, {
    competition_id: competitionId,
    type: form.type,
    provider: orNull(form.provider),
    confirmation: orNull(form.confirmation),
    cost: form.cost && !isNaN(Number(form.cost)) ? Number(form.cost) : null,
    notes: orNull(form.notes),
  });
  if (form.type === "flight") {
    b.segments = (form.legs as Leg[])
      .filter((l) => l.flight_number || l.depart_airport || l.arrive_airport || l.depart_time)
      .map((l) => ({
        ...l,
        airline: orNull(l.airline) || b.provider,
        confirmation: orNull(l.confirmation) || b.confirmation,
        depart_airport: l.depart_airport.trim().toUpperCase(),
        arrive_airport: l.arrive_airport.trim().toUpperCase(),
      }));
    // A hand-edited total wins over the parsed fare breakdown.
    if (costChanged) { b.fare = null; b.outbound_cost = null; b.return_cost = null; }
  } else {
    b.segments = [];
    b.fare = null;
    b.outbound_cost = null; b.return_cost = null;
    if (form.type === "hotel") {
      Object.assign(b, {
        address: orNull(form.address), check_in: orNull(form.check_in), check_in_time: orNull(form.check_in_time),
        check_out: orNull(form.check_out), check_out_time: orNull(form.check_out_time),
      });
    } else {
      Object.assign(b, {
        pickup_location: orNull(form.pickup_location), pickup_at: orNull(form.pickup_at),
        dropoff_location: orNull(form.dropoff_location), dropoff_at: orNull(form.dropoff_at),
      });
    }
  }
  return b;
}

type Props = { form: any; setForm: (fn: (f: any) => any) => void; styles: any };

export default function BookingReviewFields({ form, setForm, styles }: Props) {
  const own = useThemedStyles(makeStyles);
  const set = (k: string) => (v: string) => setForm((f: any) => ({ ...f, [k]: v }));
  const setLeg = (i: number, k: keyof Leg, v: any) =>
    setForm((f: any) => ({ ...f, legs: f.legs.map((l: Leg, j: number) => (j === i ? { ...l, [k]: v } : l)) }));
  const legs: Leg[] = form.legs || [];

  const Input = ({ label, k, value, onChange, keyboardType, multiline, autoCapitalize, testID, inRow }: any) => (
    <View style={inRow ? { flex: 1 } : undefined}>
      <Text style={styles.label}>{label}</Text>
      <TextInput
        style={[styles.fieldInput, multiline && { minHeight: 70, textAlignVertical: "top" }]}
        value={value ?? form[k] ?? ""}
        onChangeText={onChange || set(k)}
        keyboardType={keyboardType}
        multiline={multiline}
        autoCapitalize={autoCapitalize}
        placeholderTextColor={colors.textTertiary}
        testID={testID || `inbox-booking-${k}`}
      />
    </View>
  );

  const DateTime = ({ label, value, onChange, testID }: { label: string; value: string; onChange: (v: string) => void; testID: string }) => {
    const date = (value || "").slice(0, 10);
    const time = (value || "").slice(11, 16);
    const join = (d: string, t: string) => (d ? (t ? `${d}T${t}` : d) : "");
    return (
      <>
        <Text style={styles.label}>{label}</Text>
        <View style={own.row}>
          <View style={{ flex: 1.2 }}><DateField value={date} onChange={(d) => onChange(join(d, time))} testID={`${testID}-date`} /></View>
          <View style={{ flex: 1 }}><TimeField clearable={false} value={time} onChange={(t) => onChange(join(date, t))} testID={`${testID}-time`} /></View>
        </View>
      </>
    );
  };

  const providerLabel = form.type === "flight" ? "Airline" : form.type === "hotel" ? "Hotel name" : "Rental company";

  return (
    <>
      {Input({ label: providerLabel, k: "provider" })}
      {Input({ label: "Confirmation #", k: "confirmation", autoCapitalize: "characters" })}
      {Input({ label: "Total cost", k: "cost", keyboardType: "decimal-pad" })}

      {form.type === "flight" && (
        <>
          {legs.map((l, i) => (
            <View key={i} style={own.legCard} testID={`inbox-leg-${i}`}>
              <View style={own.legHead}>
                <View style={own.row}>
                  {(["outbound", "return"] as const).map((dir) => (
                    <TouchableOpacity key={dir} onPress={() => setLeg(i, "direction", dir)} style={[styles.chip, l.direction === dir && styles.chipActive]} testID={`inbox-leg-${i}-${dir}`}>
                      <Text style={[styles.chipText, l.direction === dir && styles.chipTextActive]}>{dir === "outbound" ? "Departing" : "Returning"}</Text>
                    </TouchableOpacity>
                  ))}
                </View>
                {legs.length > 1 && (
                  <TouchableOpacity onPress={() => setForm((f: any) => ({ ...f, legs: f.legs.filter((_: Leg, j: number) => j !== i) }))} hitSlop={10} testID={`inbox-leg-${i}-remove`} accessibilityLabel="Remove flight">
                    <Ionicons name="trash-outline" size={18} color={colors.textSecondary} />
                  </TouchableOpacity>
                )}
              </View>
              <View style={own.row}>
                {Input({ label: "Airline", value: l.airline, onChange: (v: string) => setLeg(i, "airline", v), testID: `inbox-leg-${i}-airline`, inRow: true })}
                {Input({ label: "Flight #", value: l.flight_number, onChange: (v: string) => setLeg(i, "flight_number", v), testID: `inbox-leg-${i}-flight_number`, inRow: true })}
              </View>
              <View style={own.row}>
                {Input({ label: "From (airport)", value: l.depart_airport, onChange: (v: string) => setLeg(i, "depart_airport", v), autoCapitalize: "characters", testID: `inbox-leg-${i}-depart_airport`, inRow: true })}
                {Input({ label: "To (airport)", value: l.arrive_airport, onChange: (v: string) => setLeg(i, "arrive_airport", v), autoCapitalize: "characters", testID: `inbox-leg-${i}-arrive_airport`, inRow: true })}
              </View>
              {DateTime({ label: "Departs", value: l.depart_time, onChange: (v) => setLeg(i, "depart_time", v), testID: `inbox-leg-${i}-depart` })}
              {DateTime({ label: "Arrives", value: l.arrive_time, onChange: (v) => setLeg(i, "arrive_time", v), testID: `inbox-leg-${i}-arrive` })}
              {!!l.passengers?.length && <Text style={styles.hint}>Passengers: {l.passengers.join(", ")}</Text>}
            </View>
          ))}
          <TouchableOpacity
            style={own.addLeg}
            onPress={() => setForm((f: any) => ({ ...f, legs: [...(f.legs || []), blankLeg(f.legs?.length ? "return" : "outbound", f.provider, f.confirmation)] }))}
            testID="inbox-leg-add"
          >
            <Ionicons name="add" size={16} color={colors.accent} />
            <Text style={own.addLegText}>Add a flight</Text>
          </TouchableOpacity>
        </>
      )}

      {form.type === "hotel" && (
        <>
          {Input({ label: "Address", k: "address", multiline: true })}
          <Text style={styles.label}>Check-in</Text>
          <View style={own.row}>
            <View style={{ flex: 1.2 }}><DateField value={form.check_in} onChange={set("check_in")} testID="inbox-booking-check_in" /></View>
            <View style={{ flex: 1 }}><TimeField clearable={false} value={form.check_in_time} onChange={set("check_in_time")} testID="inbox-booking-check_in_time" /></View>
          </View>
          <Text style={styles.label}>Check-out</Text>
          <View style={own.row}>
            <View style={{ flex: 1.2 }}><DateField value={form.check_out} onChange={set("check_out")} testID="inbox-booking-check_out" /></View>
            <View style={{ flex: 1 }}><TimeField clearable={false} value={form.check_out_time} onChange={set("check_out_time")} testID="inbox-booking-check_out_time" /></View>
          </View>
        </>
      )}

      {form.type === "car" && (
        <>
          {Input({ label: "Pickup location", k: "pickup_location" })}
          {DateTime({ label: "Pickup", value: form.pickup_at, onChange: set("pickup_at"), testID: "inbox-booking-pickup" })}
          {Input({ label: "Drop-off location", k: "dropoff_location" })}
          {DateTime({ label: "Drop-off", value: form.dropoff_at, onChange: set("dropoff_at"), testID: "inbox-booking-dropoff" })}
        </>
      )}

      {Input({ label: "Notes (anything that doesn't fit above)", k: "notes", multiline: true })}
    </>
  );
}

const makeStyles = () => ({
  row: { flexDirection: "row" as const, gap: spacing.sm, alignItems: "flex-start" as const },
  legCard: {
    marginTop: spacing.md, padding: spacing.md, borderRadius: radius.md,
    borderWidth: 1, borderColor: colors.border, backgroundColor: colors.cardSubtle,
  },
  legHead: { flexDirection: "row" as const, justifyContent: "space-between" as const, alignItems: "center" as const },
  addLeg: {
    flexDirection: "row" as const, alignItems: "center" as const, gap: 4, alignSelf: "flex-start" as const,
    marginTop: spacing.md, paddingVertical: spacing.sm, paddingHorizontal: spacing.md,
    borderRadius: radius.pill, borderWidth: 1, borderColor: colors.accentBorder, minHeight: 44,
  },
  addLegText: { color: colors.accent, fontWeight: "600" as const },
});
