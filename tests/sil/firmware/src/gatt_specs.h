#pragma once

#include <stdint.h>
#include <stddef.h>
#include <string.h>

// ============================================================================
// Bluetooth SIG 16-bit GATT UUIDs
// ============================================================================

// Fitness Machine Service (FTMS 1.0)
constexpr const char* UUID_SVC_FTMS            = "1826";
constexpr const char* UUID_CHR_FTMS_FEATURE    = "2ACC";
constexpr const char* UUID_CHR_INDOOR_BIKE     = "2AD2";
constexpr const char* UUID_CHR_TRAINING_STATUS = "2AD3";
constexpr const char* UUID_CHR_INCLINATION_RNG = "2AD5";
constexpr const char* UUID_CHR_RESISTANCE_RNG  = "2AD6";
constexpr const char* UUID_CHR_POWER_RNG       = "2AD8";
constexpr const char* UUID_CHR_FTMS_CONTROL    = "2AD9";
constexpr const char* UUID_CHR_FTMS_STATUS     = "2ADA";

// Heart Rate Service (HRS 1.0)
constexpr const char* UUID_SVC_HRS             = "180D";
constexpr const char* UUID_CHR_HR_MEASUREMENT  = "2A37";
constexpr const char* UUID_CHR_HR_LOCATION     = "2A38";
constexpr const char* UUID_CHR_HR_CONTROL      = "2A39";

// Cycling Power Service (CPS 1.1)
constexpr const char* UUID_SVC_CPS             = "1818";
constexpr const char* UUID_CHR_CPS_MEASUREMENT = "2A63";
constexpr const char* UUID_CHR_CPS_FEATURE     = "2A65";
constexpr const char* UUID_CHR_CPS_LOCATION    = "2A5D";

// ============================================================================
// FTMS Feature Bitmasks (FTMS 1.0 Section 4.3)
// ============================================================================

constexpr uint32_t FTMS_FEAT_AVG_SPEED        = (1UL << 0);
constexpr uint32_t FTMS_FEAT_CADENCE          = (1UL << 1);
constexpr uint32_t FTMS_FEAT_TOTAL_DISTANCE   = (1UL << 2);
constexpr uint32_t FTMS_FEAT_INCLINATION      = (1UL << 3);
constexpr uint32_t FTMS_FEAT_RESISTANCE       = (1UL << 7);
constexpr uint32_t FTMS_FEAT_EXPENDED_ENERGY  = (1UL << 9);
constexpr uint32_t FTMS_FEAT_HEART_RATE       = (1UL << 10);
constexpr uint32_t FTMS_FEAT_ELAPSED_TIME     = (1UL << 12);
constexpr uint32_t FTMS_FEAT_POWER            = (1UL << 14);

constexpr uint32_t FTMS_TARGET_RESISTANCE     = (1UL << 2);
constexpr uint32_t FTMS_TARGET_POWER          = (1UL << 3);
constexpr uint32_t FTMS_TARGET_BIKE_SIM       = (1UL << 13);

// ============================================================================
// FTMS Indoor Bike Data Flags (FTMS 1.0 Section 4.9)
// ============================================================================

constexpr uint16_t IBD_FLAG_MORE_DATA         = (1U << 0); // 0 = Instantaneous Speed present, 1 = absent
constexpr uint16_t IBD_FLAG_AVG_SPEED         = (1U << 1);
constexpr uint16_t IBD_FLAG_INST_CADENCE      = (1U << 2);
constexpr uint16_t IBD_FLAG_AVG_CADENCE       = (1U << 3);
constexpr uint16_t IBD_FLAG_TOTAL_DISTANCE    = (1U << 4);
constexpr uint16_t IBD_FLAG_RESISTANCE        = (1U << 5);
constexpr uint16_t IBD_FLAG_INST_POWER        = (1U << 6);
constexpr uint16_t IBD_FLAG_AVG_POWER         = (1U << 7);
constexpr uint16_t IBD_FLAG_EXPENDED_ENERGY   = (1U << 8);
constexpr uint16_t IBD_FLAG_HEART_RATE        = (1U << 9);
constexpr uint16_t IBD_FLAG_MET               = (1U << 10);
constexpr uint16_t IBD_FLAG_ELAPSED_TIME      = (1U << 11);
constexpr uint16_t IBD_FLAG_REMAINING_TIME    = (1U << 12);

// ============================================================================
// FTMS Control Point Op Codes & Result Codes (FTMS 1.0 Section 4.16)
// ============================================================================

constexpr uint8_t FTMS_OP_REQUEST_CONTROL     = 0x00;
constexpr uint8_t FTMS_OP_RESET               = 0x01;
constexpr uint8_t FTMS_OP_SET_RESISTANCE      = 0x04;
constexpr uint8_t FTMS_OP_SET_TARGET_POWER    = 0x05;
constexpr uint8_t FTMS_OP_START_RESUME        = 0x07;
constexpr uint8_t FTMS_OP_STOP_PAUSE          = 0x08;
constexpr uint8_t FTMS_OP_SET_BIKE_SIM        = 0x11;
constexpr uint8_t FTMS_OP_RESPONSE            = 0x80;

constexpr uint8_t FTMS_RES_SUCCESS            = 0x01;
constexpr uint8_t FTMS_RES_NOT_SUPPORTED      = 0x02;
constexpr uint8_t FTMS_RES_INVALID_PARAM      = 0x03;
constexpr uint8_t FTMS_RES_OP_FAILED          = 0x04;
constexpr uint8_t FTMS_RES_CONTROL_NOT_PERM   = 0x05;

// ============================================================================
// FTMS Status Op Codes (FTMS 1.0 Section 4.17)
// ============================================================================

constexpr uint8_t FTMS_ST_RESET               = 0x01;
constexpr uint8_t FTMS_ST_STOP_PAUSE          = 0x02;
constexpr uint8_t FTMS_ST_START_RESUME        = 0x04;
constexpr uint8_t FTMS_ST_TARGET_RESISTANCE   = 0x07;
constexpr uint8_t FTMS_ST_TARGET_POWER        = 0x08;
constexpr uint8_t FTMS_ST_BIKE_SIM            = 0x12;
constexpr uint8_t FTMS_ST_CONTROL_LOST        = 0xFF;

// ============================================================================
// Heart Rate Service Flags (HRS 1.0 Section 3.1)
// ============================================================================

constexpr uint8_t HRS_FLAG_16BIT              = (1U << 0);
constexpr uint8_t HRS_FLAG_CONTACT_NOT_DET    = 0x04; // bits 2:1 = 10
constexpr uint8_t HRS_FLAG_CONTACT_DET        = 0x06; // bits 2:1 = 11
constexpr uint8_t HRS_FLAG_ENERGY_EXPENDED    = (1U << 3);
constexpr uint8_t HRS_FLAG_RR_INTERVAL        = (1U << 4);
constexpr uint8_t HRS_CP_RESET_ENERGY         = 0x01;

// ============================================================================
// Cycling Power Service Flags & Features (CPS 1.1 Section 3.1 & 3.2)
// ============================================================================

constexpr uint16_t CPS_FLAG_PEDAL_BALANCE     = (1U << 0);
constexpr uint16_t CPS_FLAG_PEDAL_BAL_LEFT    = (1U << 1);
constexpr uint16_t CPS_FLAG_WHEEL_REV         = (1U << 4);
constexpr uint16_t CPS_FLAG_CRANK_REV         = (1U << 5);

constexpr uint32_t CPS_FEAT_PEDAL_BALANCE     = (1UL << 0);
constexpr uint32_t CPS_FEAT_CRANK_REV         = (1UL << 3);

// ============================================================================
// Little-Endian Serialization Helpers
// ============================================================================

inline void put_u16_le(uint8_t* dst, uint16_t v) {
    dst[0] = static_cast<uint8_t>(v & 0xFF);
    dst[1] = static_cast<uint8_t>((v >> 8) & 0xFF);
}

inline void put_i16_le(uint8_t* dst, int16_t v) {
    put_u16_le(dst, static_cast<uint16_t>(v));
}

inline void put_u24_le(uint8_t* dst, uint32_t v) {
    dst[0] = static_cast<uint8_t>(v & 0xFF);
    dst[1] = static_cast<uint8_t>((v >> 8) & 0xFF);
    dst[2] = static_cast<uint8_t>((v >> 16) & 0xFF);
}

inline void put_u32_le(uint8_t* dst, uint32_t v) {
    dst[0] = static_cast<uint8_t>(v & 0xFF);
    dst[1] = static_cast<uint8_t>((v >> 8) & 0xFF);
    dst[2] = static_cast<uint8_t>((v >> 16) & 0xFF);
    dst[3] = static_cast<uint8_t>((v >> 24) & 0xFF);
}

inline int16_t get_i16_le(const uint8_t* src) {
    uint16_t u = static_cast<uint16_t>(src[0]) | (static_cast<uint16_t>(src[1]) << 8);
    return static_cast<int16_t>(u);
}

// ============================================================================
// Standard Packet Encoders
// ============================================================================

struct BikeTelemetry {
    uint16_t speed_001kmh;     // 0.01 km/h
    uint16_t avg_speed_001kmh; // 0.01 km/h
    uint16_t cadence_x2;       // 0.5 rpm
    uint16_t avg_cadence_x2;   // 0.5 rpm
    uint32_t total_dist_m;     // 1 m (24-bit)
    int16_t  resistance_level; // unitless (integer level)
    int16_t  power_w;          // 1 W
    int16_t  avg_power_w;      // 1 W
    uint16_t total_kcal;       // 1 kcal
    uint16_t kcal_per_hr;      // 1 kcal/h
    uint8_t  kcal_per_min;     // 1 kcal/min
    uint8_t  hr_bpm;           // 1 bpm
    uint8_t  met_x10;          // 0.1 MET
    uint16_t elapsed_s;        // 1 s
    uint16_t remaining_s;      // 1 s
};

/// Build an FTMS Indoor Bike Data (0x2AD2) payload matching the exact Bluetooth SIG field order.
/// Returns payload length, or 0 if buffer is too small.
inline size_t encode_indoor_bike_data(uint8_t* out, size_t cap, uint16_t flags, const BikeTelemetry& t) {
    size_t pos = 0;
    auto need = [&](size_t n) -> bool { return pos + n <= cap; };
    if (!need(2)) return 0;
    put_u16_le(out + pos, flags);
    pos += 2;

    // Bit 0 == 0 => Instantaneous Speed present (inverted flag per FTMS spec!)
    if ((flags & IBD_FLAG_MORE_DATA) == 0) {
        if (!need(2)) return 0;
        put_u16_le(out + pos, t.speed_001kmh);
        pos += 2;
    }
    if (flags & IBD_FLAG_AVG_SPEED) {
        if (!need(2)) return 0;
        put_u16_le(out + pos, t.avg_speed_001kmh);
        pos += 2;
    }
    if (flags & IBD_FLAG_INST_CADENCE) {
        if (!need(2)) return 0;
        put_u16_le(out + pos, t.cadence_x2);
        pos += 2;
    }
    if (flags & IBD_FLAG_AVG_CADENCE) {
        if (!need(2)) return 0;
        put_u16_le(out + pos, t.avg_cadence_x2);
        pos += 2;
    }
    if (flags & IBD_FLAG_TOTAL_DISTANCE) {
        if (!need(3)) return 0;
        put_u24_le(out + pos, t.total_dist_m);
        pos += 3;
    }
    if (flags & IBD_FLAG_RESISTANCE) {
        if (!need(2)) return 0;
        put_i16_le(out + pos, t.resistance_level);
        pos += 2;
    }
    if (flags & IBD_FLAG_INST_POWER) {
        if (!need(2)) return 0;
        put_i16_le(out + pos, t.power_w);
        pos += 2;
    }
    if (flags & IBD_FLAG_AVG_POWER) {
        if (!need(2)) return 0;
        put_i16_le(out + pos, t.avg_power_w);
        pos += 2;
    }
    if (flags & IBD_FLAG_EXPENDED_ENERGY) {
        if (!need(5)) return 0;
        put_u16_le(out + pos, t.total_kcal);
        put_u16_le(out + pos + 2, t.kcal_per_hr);
        out[pos + 4] = t.kcal_per_min;
        pos += 5;
    }
    if (flags & IBD_FLAG_HEART_RATE) {
        if (!need(1)) return 0;
        out[pos] = t.hr_bpm;
        pos += 1;
    }
    if (flags & IBD_FLAG_MET) {
        if (!need(1)) return 0;
        out[pos] = t.met_x10;
        pos += 1;
    }
    if (flags & IBD_FLAG_ELAPSED_TIME) {
        if (!need(2)) return 0;
        put_u16_le(out + pos, t.elapsed_s);
        pos += 2;
    }
    if (flags & IBD_FLAG_REMAINING_TIME) {
        if (!need(2)) return 0;
        put_u16_le(out + pos, t.remaining_s);
        pos += 2;
    }
    return pos;
}

/// Build an HRS Heart Rate Measurement (0x2A37) payload.
inline size_t encode_hr_measurement(
    uint8_t* out,
    size_t cap,
    uint8_t flags,
    uint16_t bpm,
    uint16_t energy_kj,
    uint16_t rr_1024s
) {
    size_t pos = 0;
    auto need = [&](size_t n) -> bool { return pos + n <= cap; };
    if (!need(1)) return 0;
    out[pos++] = flags;
    if (flags & HRS_FLAG_16BIT) {
        if (!need(2)) return 0;
        put_u16_le(out + pos, bpm);
        pos += 2;
    } else {
        if (!need(1)) return 0;
        out[pos++] = static_cast<uint8_t>(bpm > 255 ? 255 : bpm);
    }
    if (flags & HRS_FLAG_ENERGY_EXPENDED) {
        if (!need(2)) return 0;
        put_u16_le(out + pos, energy_kj);
        pos += 2;
    }
    if (flags & HRS_FLAG_RR_INTERVAL) {
        if (!need(2)) return 0;
        put_u16_le(out + pos, rr_1024s);
        pos += 2;
    }
    return pos;
}

/// Build a CPS Cycling Power Measurement (0x2A63) payload.
inline size_t encode_cps_measurement(
    uint8_t* out,
    size_t cap,
    uint16_t flags,
    int16_t power_w,
    uint8_t pedal_balance_half_pct,
    uint16_t cum_crank_revs,
    uint16_t last_crank_event_1024s
) {
    size_t pos = 0;
    auto need = [&](size_t n) -> bool { return pos + n <= cap; };
    if (!need(4)) return 0;
    put_u16_le(out + pos, flags);
    pos += 2;
    put_i16_le(out + pos, power_w);
    pos += 2;
    if (flags & CPS_FLAG_PEDAL_BALANCE) {
        if (!need(1)) return 0;
        out[pos++] = pedal_balance_half_pct;
    }
    if (flags & CPS_FLAG_CRANK_REV) {
        if (!need(4)) return 0;
        put_u16_le(out + pos, cum_crank_revs);
        put_u16_le(out + pos + 2, last_crank_event_1024s);
        pos += 4;
    }
    return pos;
}

inline void encode_ftms_feature(uint8_t out[8], uint32_t machine_feats, uint32_t target_feats) {
    put_u32_le(out, machine_feats);
    put_u32_le(out + 4, target_feats);
}

inline void encode_range_i16(uint8_t out[6], int16_t min_v, int16_t max_v, uint16_t step) {
    put_i16_le(out, min_v);
    put_i16_le(out + 2, max_v);
    put_u16_le(out + 4, step);
}
