#include <Arduino.h>
#include <ArduinoBLE.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "gatt_specs.h"

// ============================================================================
// Device Profiles (persisted across NVIC_SystemReset in nRF52840 GPREGRET2)
// ============================================================================

enum ProfileId : uint32_t {
    PROF_FULL_TRAINER        = 0, // FTMS (ERG+SIM+Ranges) + HRS + CPS
    PROF_ERG_SIM_NO_HRS      = 1, // FTMS (ERG+SIM+Ranges), HR only in IBD
    PROF_ERG_ONLY            = 2, // FTMS (ERG+PowerRange, no SIM)
    PROF_SIM_ONLY            = 3, // FTMS (SIM+InclinationRange, no ERG)
    PROF_METERS_ONLY         = 4, // FTMS (IBD+Feature target=0, Control Point present)
    PROF_STRICT_RANGES       = 5, // FTMS (ERG 50..350W step 5W, SIM -0.5%..+1.0%) + HRS
    PROF_NO_INCLINATION_RNG  = 6, // FTMS (ERG+SIM, PowerRange, no 0x2AD5)
    PROF_HRS_ONLY            = 7, // Standalone Heart Rate Monitor (0x180D only)
    PROF_CPS_ONLY            = 8, // Standalone Cycling Power Meter (0x1818 only)
    PROF_COUNT               = 9
};

struct ProfileDef {
    ProfileId id;
    const char* key;
    const char* adv_name;
    bool has_ftms;
    bool has_hrs;
    bool has_cps;
    bool ftms_erg;
    bool ftms_sim;
    bool ftms_control_point;
    bool ftms_power_range;
    bool ftms_inclination_range;
    bool ftms_resistance_range;
    bool ftms_status;
    int16_t min_power;
    int16_t max_power;
    uint16_t power_step;
    int16_t min_grade_01pct; // 0.1% resolution
    int16_t max_grade_01pct; // 0.1% resolution
    uint16_t default_ibd_flags;
};

// All FTMS profiles default to bit0=0 (Instantaneous Speed present) so every
// notification is a self-contained FTMS record; split packets use SET SPLIT_IBD 1.
static const ProfileDef PROFILES[PROF_COUNT] = {
    {
        PROF_FULL_TRAINER, "full_trainer", "SL-FullTrainer",
        true, true, true,
        true, true, true, true, true, true, true,
        0, 1500, 1, -150, 200,
        IBD_FLAG_INST_CADENCE | IBD_FLAG_INST_POWER | IBD_FLAG_HEART_RATE
    },
    {
        PROF_ERG_SIM_NO_HRS, "erg_sim_no_hrs", "SL-TrainerOnly",
        true, false, false,
        true, true, true, true, true, true, true,
        0, 1200, 1, -100, 150,
        IBD_FLAG_INST_CADENCE | IBD_FLAG_INST_POWER | IBD_FLAG_HEART_RATE
    },
    {
        PROF_ERG_ONLY, "erg_only", "SL-ErgOnly",
        true, false, false,
        true, false, true, true, false, false, true,
        20, 1000, 1, 0, 0,
        IBD_FLAG_INST_CADENCE | IBD_FLAG_INST_POWER
    },
    {
        PROF_SIM_ONLY, "sim_only", "SL-SimOnly",
        true, false, false,
        false, true, true, false, true, false, true,
        0, 0, 0, -100, 150,
        IBD_FLAG_INST_CADENCE | IBD_FLAG_INST_POWER
    },
    {
        // Control Point + Status exposed so tests verify Spinlock writes zero commands when target features == 0
        PROF_METERS_ONLY, "meters_only", "SL-MetersOnly",
        true, false, false,
        false, false, true, false, false, false, true,
        0, 0, 0, 0, 0,
        IBD_FLAG_INST_CADENCE | IBD_FLAG_INST_POWER | IBD_FLAG_HEART_RATE
    },
    {
        // Narrow inclination range (-0.5%..+1.0%) ensures both Kerber (-1.23%) and Late for Class (+3.26%) clamp
        PROF_STRICT_RANGES, "strict_ranges", "SL-StrictRange",
        true, true, false,
        true, true, true, true, true, false, true,
        50, 350, 5, -5, 10,
        IBD_FLAG_INST_CADENCE | IBD_FLAG_INST_POWER
    },
    {
        PROF_NO_INCLINATION_RNG, "no_incl_range", "SL-NoInclRng",
        true, false, false,
        true, true, true, true, false, false, true,
        0, 1200, 1, -200, 250,
        IBD_FLAG_INST_CADENCE | IBD_FLAG_INST_POWER
    },
    {
        PROF_HRS_ONLY, "hrs_only", "SL-HRStrap",
        false, true, false,
        false, false, false, false, false, false, false,
        0, 0, 0, 0, 0, 0
    },
    {
        PROF_CPS_ONLY, "cps_only", "SL-PowerMeter",
        false, false, true,
        false, false, false, false, false, false, false,
        0, 0, 0, 0, 0, 0
    }
};

// Retained across NVIC_SystemReset() in nRF52840 hardware retention register GPREGRET2
// (GPREGRET is used by the Arduino bootloader for DFU magic 0xB1; GPREGRET2 is free).
static constexpr uint32_t RETAIN_TAG_MASK = 0xF0UL;
static constexpr uint32_t RETAIN_TAG_VAL  = 0xA0UL;

static ProfileId load_retained_profile() {
    uint32_t reg = NRF_POWER->GPREGRET2 & 0xFFUL;
    if ((reg & RETAIN_TAG_MASK) == RETAIN_TAG_VAL) {
        uint32_t pid = reg & 0x0FUL;
        if (pid < PROF_COUNT) {
            return static_cast<ProfileId>(pid);
        }
    }
    return PROF_FULL_TRAINER;
}

static void store_retained_profile(ProfileId id) {
    NRF_POWER->GPREGRET2 = RETAIN_TAG_VAL | (static_cast<uint32_t>(id) & 0x0FUL);
}

// ============================================================================
// GATT Objects & Persistent Advertising Buffers
// ============================================================================

static const ProfileDef* g_prof = &PROFILES[PROF_FULL_TRAINER];
static String g_mac_addr;

// Static lifetime required: BLEAdvertisingData::setRawData() retains the raw pointer!
static uint8_t g_adv_raw[31];
static BLEAdvertisingData g_adv_data;
static BLEAdvertisingData g_scan_data;

static BLEService*        g_svc_ftms = nullptr;
static BLECharacteristic* g_chr_ftms_feat = nullptr;
static BLECharacteristic* g_chr_ibd = nullptr;
static BLECharacteristic* g_chr_incl_rng = nullptr;
static BLECharacteristic* g_chr_res_rng = nullptr;
static BLECharacteristic* g_chr_pwr_rng = nullptr;
static BLECharacteristic* g_chr_ftms_ctrl = nullptr;
static BLECharacteristic* g_chr_ftms_status = nullptr;

static BLEService*        g_svc_hrs = nullptr;
static BLECharacteristic* g_chr_hr = nullptr;
static BLECharacteristic* g_chr_hr_loc = nullptr;
static BLECharacteristic* g_chr_hr_ctrl = nullptr;

static BLEService*        g_svc_cps = nullptr;
static BLECharacteristic* g_chr_cps_meas = nullptr;
static BLECharacteristic* g_chr_cps_feat = nullptr;
static BLECharacteristic* g_chr_cps_loc = nullptr;

// ============================================================================
// Control Point Write Ring Queue (populated in BLEWritten callback, drained in loop)
// ============================================================================

struct CtrlWriteMsg {
    uint8_t data[20];
    int len;
};

static constexpr size_t CTRL_Q_CAP = 8;
static CtrlWriteMsg g_ctrl_q[CTRL_Q_CAP];
static volatile size_t g_ctrl_q_head = 0;
static volatile size_t g_ctrl_q_tail = 0;
static volatile bool g_ctrl_q_overflow = false;
static volatile bool g_hr_reset_energy_req = false;

static void on_ftms_ctrl_written(BLEDevice /*central*/, BLECharacteristic chr) {
    size_t next_head = (g_ctrl_q_head + 1) % CTRL_Q_CAP;
    if (next_head == g_ctrl_q_tail) {
        g_ctrl_q_overflow = true;
        return;
    }
    int n = chr.valueLength();
    if (n > 20) n = 20;
    if (n < 0) n = 0;
    chr.readValue(g_ctrl_q[g_ctrl_q_head].data, n);
    g_ctrl_q[g_ctrl_q_head].len = n;
    g_ctrl_q_head = next_head;
}

static void on_hr_ctrl_written(BLEDevice /*central*/, BLECharacteristic chr) {
    if (chr.valueLength() >= 1 && chr.value()[0] == HRS_CP_RESET_ENERGY) {
        g_hr_reset_energy_req = true;
    }
}

// ============================================================================
// Runtime Emulator State
// ============================================================================

enum SimMode : uint8_t {
    MODE_MANUAL    = 0,
    MODE_ERG_TRACK = 1,
    MODE_SIM_TRACK = 2
};

struct EmulatorState {
    bool connected = false;
    bool advertising = false;
    bool adv_retry_needed = false;
    uint32_t adv_next_retry_ms = 0;
    String central_addr;

    // Subscription states (edge-detected for logging)
    bool sub_ibd = false;
    bool sub_ctrl = false;
    bool sub_status = false;
    bool sub_hr = false;
    bool sub_cps = false;

    // FTMS Control Point state machine
    bool has_control = false;
    bool running = false;
    bool paused = false;
    bool erg_active = false;
    bool sim_active = false;
    int16_t target_power_w = 0;
    int16_t sim_wind_001ms = 0;
    int16_t sim_grade_001pct = 0;
    uint8_t sim_crr = 40;
    uint8_t sim_cw = 51;
    uint8_t target_resistance_01 = 0;

    // Telemetry configuration & live values
    SimMode mode = MODE_ERG_TRACK;
    uint16_t ibd_flags = IBD_FLAG_INST_CADENCE | IBD_FLAG_INST_POWER | IBD_FLAG_HEART_RATE;
    bool split_ibd = false;
    uint8_t hrs_flags = HRS_FLAG_CONTACT_DET; // 8-bit, contact detected
    uint16_t rate_ms = 250;

    int16_t manual_power_w = 180;
    uint16_t manual_cadence_x2 = 172; // 86.0 rpm
    uint16_t manual_hr_bpm = 142;
    uint16_t manual_speed_001kmh = 3000; // 30.00 km/h

    float cur_power_w = 180.0f;
    float cur_cadence_rpm = 86.0f;
    float cur_hr_bpm = 142.0f;
    float total_dist_m = 0.0f;
    float total_energy_kj = 0.0f;
    uint16_t elapsed_s = 0;
    uint16_t cps_crank_revs = 0;
    uint16_t cps_last_crank_1024s = 0;
    float cps_crank_accum = 0.0f;

    // Fault injection knobs
    uint32_t silence_until_ms = 0;
    bool fault_reject_active = false;
    uint8_t fault_reject_op = 0;
    uint8_t fault_reject_code = FTMS_RES_OP_FAILED;
    uint8_t fault_drop_acks = 0;
    bool fault_send_truncated_bike = false;
    bool fault_send_truncated_hr = false;
    bool log_tx = false;
};

static EmulatorState g_st;
static uint32_t g_last_tx_ms = 0;
static uint32_t g_last_sec_ms = 0;
static char g_serial_buf[256];
static size_t g_serial_len = 0;
static bool g_serial_overflow = false;

static void reset_session_control_state() {
    g_st.has_control = false;
    g_st.running = false;
    g_st.paused = false;
    g_st.erg_active = false;
    g_st.sim_active = false;
    g_st.target_power_w = 0;
    g_st.sim_wind_001ms = 0;
    g_st.sim_grade_001pct = 0;
    g_st.sim_crr = 40;
    g_st.sim_cw = 51;
    g_st.target_resistance_01 = 0;
    g_ctrl_q_head = 0;
    g_ctrl_q_tail = 0;
    g_ctrl_q_overflow = false;
}

static void reset_all_runtime_state() {
    reset_session_control_state();
    g_st.mode = MODE_ERG_TRACK;
    g_st.ibd_flags = g_prof->default_ibd_flags;
    g_st.split_ibd = false;
    g_st.hrs_flags = HRS_FLAG_CONTACT_DET;
    g_st.rate_ms = 250;
    g_st.manual_power_w = 180;
    g_st.manual_cadence_x2 = 172;
    g_st.manual_hr_bpm = 142;
    g_st.manual_speed_001kmh = 3000;
    g_st.cur_power_w = 180.0f;
    g_st.cur_cadence_rpm = 86.0f;
    g_st.cur_hr_bpm = 142.0f;
    g_st.total_dist_m = 0.0f;
    g_st.total_energy_kj = 0.0f;
    g_st.elapsed_s = 0;
    g_st.cps_crank_revs = 0;
    g_st.cps_last_crank_1024s = 0;
    g_st.cps_crank_accum = 0.0f;
    g_st.silence_until_ms = 0;
    g_st.fault_reject_active = false;
    g_st.fault_drop_acks = 0;
    g_st.fault_send_truncated_bike = false;
    g_st.fault_send_truncated_hr = false;
    g_st.log_tx = false;
    g_last_tx_ms = millis();
    g_last_sec_ms = millis();
}

static bool try_start_advertising() {
    if (BLE.advertise()) {
        g_st.advertising = true;
        g_st.adv_retry_needed = false;
        return true;
    }
    g_st.advertising = false;
    g_st.adv_retry_needed = true;
    g_st.adv_next_retry_ms = millis() + 200;
    return false;
}

// ============================================================================
// JSON Serial Logging Helpers
// ============================================================================

static void emit_hex(const uint8_t* data, size_t len) {
    static const char HEXC[] = "0123456789abcdef";
    for (size_t i = 0; i < len; ++i) {
        Serial.write(HEXC[(data[i] >> 4) & 0x0F]);
        Serial.write(HEXC[data[i] & 0x0F]);
    }
}

static void emit_services_json() {
    Serial.print('[');
    bool first = true;
    if (g_prof->has_ftms) { Serial.print("\"1826\""); first = false; }
    if (g_prof->has_hrs)  { if (!first) Serial.print(','); Serial.print("\"180D\""); first = false; }
    if (g_prof->has_cps)  { if (!first) Serial.print(','); Serial.print("\"1818\""); }
    Serial.print(']');
}

static void emit_boot_or_info(const char* event_name) {
    Serial.print("{\"event\":\"");
    Serial.print(event_name);
    Serial.print("\",\"profile\":\"");
    Serial.print(g_prof->key);
    Serial.print("\",\"name\":\"");
    Serial.print(g_prof->adv_name);
    Serial.print("\",\"mac\":\"");
    Serial.print(g_mac_addr);
    Serial.print("\",\"connected\":");
    Serial.print(g_st.connected ? "true" : "false");
    Serial.print(",\"advertising\":");
    Serial.print(g_st.advertising ? "true" : "false");
    Serial.print(",\"has_control\":");
    Serial.print(g_st.has_control ? "true" : "false");
    Serial.print(",\"running\":");
    Serial.print(g_st.running ? "true" : "false");
    Serial.print(",\"paused\":");
    Serial.print(g_st.paused ? "true" : "false");
    Serial.print(",\"target_power\":");
    Serial.print(g_st.target_power_w);
    Serial.print(",\"sim_grade_001pct\":");
    Serial.print(g_st.sim_grade_001pct);
    Serial.print(",\"ibd_flags\":\"");
    char fbuf[8];
    snprintf(fbuf, sizeof(fbuf), "%04x", g_st.ibd_flags);
    Serial.print(fbuf);
    Serial.print("\",\"services\":");
    emit_services_json();
    Serial.println("}");
}

static void emit_sub_event(const char* chr_uuid, bool enabled) {
    Serial.print("{\"event\":\"subscribe\",\"char\":\"");
    Serial.print(chr_uuid);
    Serial.print("\",\"enabled\":");
    Serial.print(enabled ? "true" : "false");
    Serial.println("}");
}

static void poll_subscriptions() {
    auto check = [](BLECharacteristic* chr, bool& prev, const char* uuid) {
        bool now = (chr != nullptr) && chr->subscribed();
        if (now != prev) {
            prev = now;
            emit_sub_event(uuid, now);
        }
    };
    check(g_chr_ibd, g_st.sub_ibd, "2ad2");
    check(g_chr_ftms_ctrl, g_st.sub_ctrl, "2ad9");
    check(g_chr_ftms_status, g_st.sub_status, "2ada");
    check(g_chr_hr, g_st.sub_hr, "2a37");
    check(g_chr_cps_meas, g_st.sub_cps, "2a63");
}

// ============================================================================
// BLE Connect / Disconnect Event Handlers (catches fast reconnects between polls)
// ============================================================================

static void on_ble_connected(BLEDevice central) {
    g_st.connected = true;
    g_st.advertising = false;
    g_st.adv_retry_needed = false;
    g_st.central_addr = central.address();
    reset_session_control_state();
    g_last_tx_ms = millis();
    g_last_sec_ms = millis();
    digitalWrite(LED_BUILTIN, HIGH);
    Serial.print("{\"event\":\"connect\",\"central\":\"");
    Serial.print(g_st.central_addr);
    Serial.println("\"}");
}

static void on_ble_disconnected(BLEDevice central) {
    g_st.connected = false;
    reset_session_control_state();
    digitalWrite(LED_BUILTIN, LOW);
    Serial.print("{\"event\":\"disconnect\",\"central\":\"");
    Serial.print(central.address());
    Serial.println("\"}");
    poll_subscriptions();
    try_start_advertising();
}

// ============================================================================
// FTMS Control Point Handler
// ============================================================================

static void send_ftms_response(uint8_t req_op, uint8_t result_code) {
    if (!g_chr_ftms_ctrl) return;
    if (g_st.fault_drop_acks > 0) {
        g_st.fault_drop_acks--;
        Serial.print("{\"event\":\"ftms_ack_dropped\",\"op\":");
        Serial.print(req_op);
        Serial.println("}");
        return;
    }
    uint8_t resp[3] = { FTMS_OP_RESPONSE, req_op, result_code };
    g_chr_ftms_ctrl->writeValue(resp, sizeof(resp));
}

static void send_ftms_status(const uint8_t* payload, size_t len) {
    if (!g_chr_ftms_status || !g_chr_ftms_status->subscribed()) return;
    g_chr_ftms_status->writeValue(payload, len);
}

static void handle_ftms_control_write(const uint8_t* data, int len) {
    if (len <= 0) return;
    const uint8_t op = data[0];
    uint8_t res = FTMS_RES_SUCCESS;

    if (g_st.fault_reject_active && g_st.fault_reject_op == op) {
        g_st.fault_reject_active = false;
        res = g_st.fault_reject_code;
        send_ftms_response(op, res);
        Serial.print("{\"event\":\"ftms_cmd\",\"op\":");
        Serial.print(op);
        Serial.print(",\"hex\":\"");
        emit_hex(data, static_cast<size_t>(len));
        Serial.print("\",\"result\":");
        Serial.print(res);
        Serial.println(",\"injected\":true}");
        return;
    }

    switch (op) {
        case FTMS_OP_REQUEST_CONTROL:
            if (len != 1) {
                res = FTMS_RES_INVALID_PARAM;
            } else {
                g_st.has_control = true;
                res = FTMS_RES_SUCCESS;
            }
            send_ftms_response(op, res);
            Serial.print("{\"event\":\"ftms_cmd\",\"op\":0,\"action\":\"request_control\",\"result\":");
            Serial.print(res);
            Serial.println("}");
            break;

        case FTMS_OP_RESET:
            if (!g_st.has_control) {
                res = FTMS_RES_CONTROL_NOT_PERM;
            } else if (len != 1) {
                res = FTMS_RES_INVALID_PARAM;
            } else {
                // Per FTMS 1.0 Section 4.16.2.2, Reset clears targets and relinquishes control
                reset_session_control_state();
                res = FTMS_RES_SUCCESS;
            }
            send_ftms_response(op, res);
            if (res == FTMS_RES_SUCCESS) {
                uint8_t st[1] = { FTMS_ST_RESET };
                send_ftms_status(st, sizeof(st));
            }
            Serial.print("{\"event\":\"ftms_ctrl\",\"action\":\"reset\",\"result\":");
            Serial.print(res);
            Serial.println("}");
            break;

        case FTMS_OP_SET_RESISTANCE:
            if (!g_st.has_control) {
                res = FTMS_RES_CONTROL_NOT_PERM;
            } else if (!g_prof->ftms_resistance_range) {
                res = FTMS_RES_NOT_SUPPORTED;
            } else if (len != 2 || data[1] > 250) {
                res = FTMS_RES_INVALID_PARAM;
            } else {
                g_st.target_resistance_01 = data[1];
                res = FTMS_RES_SUCCESS;
            }
            send_ftms_response(op, res);
            if (res == FTMS_RES_SUCCESS) {
                uint8_t st[2] = { FTMS_ST_TARGET_RESISTANCE, g_st.target_resistance_01 };
                send_ftms_status(st, sizeof(st));
            }
            Serial.print("{\"event\":\"ftms_resistance\",\"level_01\":");
            Serial.print(g_st.target_resistance_01);
            Serial.print(",\"result\":");
            Serial.print(res);
            Serial.println("}");
            break;

        case FTMS_OP_SET_TARGET_POWER: {
            int16_t watts = (len >= 3) ? get_i16_le(data + 1) : 0;
            if (!g_st.has_control) {
                res = FTMS_RES_CONTROL_NOT_PERM;
            } else if (!g_prof->ftms_erg) {
                res = FTMS_RES_NOT_SUPPORTED;
            } else if (len != 3) {
                res = FTMS_RES_INVALID_PARAM;
            } else if (g_prof->ftms_power_range &&
                       (watts < g_prof->min_power ||
                        watts > g_prof->max_power ||
                        (g_prof->power_step > 1 &&
                         ((watts - g_prof->min_power) % static_cast<int32_t>(g_prof->power_step)) != 0))) {
                res = FTMS_RES_INVALID_PARAM;
            } else {
                g_st.target_power_w = watts;
                g_st.erg_active = true;
                g_st.sim_active = false;
                res = FTMS_RES_SUCCESS;
            }
            send_ftms_response(op, res);
            if (res == FTMS_RES_SUCCESS) {
                uint8_t st[3] = { FTMS_ST_TARGET_POWER, data[1], data[2] };
                send_ftms_status(st, sizeof(st));
            }
            Serial.print("{\"event\":\"ftms_power\",\"watts\":");
            Serial.print(watts);
            Serial.print(",\"result\":");
            Serial.print(res);
            Serial.println("}");
            break;
        }

        case FTMS_OP_START_RESUME:
            if (!g_st.has_control) {
                res = FTMS_RES_CONTROL_NOT_PERM;
            } else if (len != 1) {
                res = FTMS_RES_INVALID_PARAM;
            } else {
                g_st.running = true;
                g_st.paused = false;
                res = FTMS_RES_SUCCESS;
            }
            send_ftms_response(op, res);
            if (res == FTMS_RES_SUCCESS) {
                uint8_t st[1] = { FTMS_ST_START_RESUME };
                send_ftms_status(st, sizeof(st));
            }
            Serial.print("{\"event\":\"ftms_ctrl\",\"action\":\"start\",\"result\":");
            Serial.print(res);
            Serial.println("}");
            break;

        case FTMS_OP_STOP_PAUSE: {
            uint8_t param = (len >= 2) ? data[1] : 0;
            if (!g_st.has_control) {
                res = FTMS_RES_CONTROL_NOT_PERM;
            } else if (len != 2 || (param != 0x01 && param != 0x02)) {
                res = FTMS_RES_INVALID_PARAM;
            } else {
                g_st.running = false;
                g_st.paused = (param == 0x02);
                if (param == 0x01) {
                    g_st.erg_active = false;
                    g_st.sim_active = false;
                }
                res = FTMS_RES_SUCCESS;
            }
            send_ftms_response(op, res);
            if (res == FTMS_RES_SUCCESS) {
                uint8_t st[2] = { FTMS_ST_STOP_PAUSE, param };
                send_ftms_status(st, sizeof(st));
            }
            Serial.print("{\"event\":\"ftms_ctrl\",\"action\":\"");
            Serial.print(param == 0x02 ? "pause" : (param == 0x01 ? "stop" : "invalid"));
            Serial.print("\",\"result\":");
            Serial.print(res);
            Serial.println("}");
            break;
        }

        case FTMS_OP_SET_BIKE_SIM: {
            int16_t wind = (len >= 3) ? get_i16_le(data + 1) : 0;
            int16_t grade = (len >= 5) ? get_i16_le(data + 3) : 0;
            uint8_t crr = (len >= 6) ? data[5] : 0;
            uint8_t cw = (len >= 7) ? data[6] : 0;
            if (!g_st.has_control) {
                res = FTMS_RES_CONTROL_NOT_PERM;
            } else if (!g_prof->ftms_sim) {
                res = FTMS_RES_NOT_SUPPORTED;
            } else if (len != 7) {
                res = FTMS_RES_INVALID_PARAM;
            } else {
                g_st.sim_wind_001ms = wind;
                g_st.sim_grade_001pct = grade;
                g_st.sim_crr = crr;
                g_st.sim_cw = cw;
                g_st.sim_active = true;
                g_st.erg_active = false;
                res = FTMS_RES_SUCCESS;
            }
            send_ftms_response(op, res);
            if (res == FTMS_RES_SUCCESS) {
                uint8_t st[7] = { FTMS_ST_BIKE_SIM, data[1], data[2], data[3], data[4], data[5], data[6] };
                send_ftms_status(st, sizeof(st));
            }
            Serial.print("{\"event\":\"ftms_sim\",\"wind\":");
            Serial.print(wind);
            Serial.print(",\"grade_001pct\":");
            Serial.print(grade);
            Serial.print(",\"crr\":");
            Serial.print(crr);
            Serial.print(",\"cw\":");
            Serial.print(cw);
            Serial.print(",\"result\":");
            Serial.print(res);
            Serial.println("}");
            break;
        }

        default:
            res = FTMS_RES_NOT_SUPPORTED;
            send_ftms_response(op, res);
            Serial.print("{\"event\":\"ftms_cmd\",\"op\":");
            Serial.print(op);
            Serial.print(",\"hex\":\"");
            emit_hex(data, static_cast<size_t>(len));
            Serial.print("\",\"result\":");
            Serial.print(res);
            Serial.println("}");
            break;
    }
}

// ============================================================================
// Telemetry Step & BLE Notifications
// ============================================================================

static void update_telemetry_and_notify(uint32_t now_ms) {
    if (!g_st.connected) return;
    if (g_st.silence_until_ms != 0) {
        if (static_cast<int32_t>(now_ms - g_st.silence_until_ms) < 0) {
            return;
        }
        // Clear silence deadline on expiry so millis() wrap never re-triggers it
        g_st.silence_until_ms = 0;
    }

    const float dt = g_st.rate_ms / 1000.0f;

    uint32_t sec_delta = (now_ms - g_last_sec_ms) / 1000UL;
    if (sec_delta > 0) {
        g_last_sec_ms += sec_delta * 1000UL;
        if (g_st.running) {
            g_st.elapsed_s = static_cast<uint16_t>(g_st.elapsed_s + sec_delta);
        }
    }

    if (g_st.mode == MODE_MANUAL) {
        g_st.cur_power_w = static_cast<float>(g_st.manual_power_w);
        g_st.cur_cadence_rpm = static_cast<float>(g_st.manual_cadence_x2) * 0.5f;
        g_st.cur_hr_bpm = static_cast<float>(g_st.manual_hr_bpm);
    } else if (g_st.mode == MODE_ERG_TRACK) {
        float desired_w = g_st.erg_active
            ? static_cast<float>(g_st.target_power_w)
            : static_cast<float>(g_st.manual_power_w);
        if (g_st.paused) {
            desired_w = 0.0f;
        }
        float alpha = 1.0f - expf(-dt / 0.4f);
        g_st.cur_power_w += (desired_w - g_st.cur_power_w) * alpha;
        g_st.cur_cadence_rpm = g_st.paused ? 0.0f : (static_cast<float>(g_st.manual_cadence_x2) * 0.5f);
        float desired_hr = g_st.paused ? 95.0f : (90.0f + g_st.cur_power_w * 0.28f);
        if (desired_hr > 185.0f) desired_hr = 185.0f;
        g_st.cur_hr_bpm += (desired_hr - g_st.cur_hr_bpm) * (1.0f - expf(-dt / 4.0f));
    } else { // MODE_SIM_TRACK
        float grade_pct = static_cast<float>(g_st.sim_grade_001pct) * 0.01f;
        float desired_w = g_st.paused ? 0.0f : (static_cast<float>(g_st.manual_power_w) + grade_pct * 15.0f);
        if (desired_w < 0.0f) desired_w = 0.0f;
        float alpha = 1.0f - expf(-dt / 0.5f);
        g_st.cur_power_w += (desired_w - g_st.cur_power_w) * alpha;
        g_st.cur_cadence_rpm = g_st.paused ? 0.0f : fmaxf(55.0f, 90.0f - grade_pct * 1.5f);
        g_st.cur_hr_bpm = static_cast<float>(g_st.manual_hr_bpm);
    }

    int16_t power_out = static_cast<int16_t>(lroundf(g_st.cur_power_w));
    uint16_t cad_x2_out = static_cast<uint16_t>(lroundf(fmaxf(0.0f, g_st.cur_cadence_rpm) * 2.0f));
    uint16_t hr_out = static_cast<uint16_t>(lroundf(fmaxf(0.0f, g_st.cur_hr_bpm)));

    // Accumulate CPS crank revolutions with interpolated last-event timestamp (1/1024 s)
    if (g_st.cur_cadence_rpm > 0.1f) {
        float rps = g_st.cur_cadence_rpm / 60.0f;
        g_st.cps_crank_accum += rps * dt;
        if (g_st.cps_crank_accum >= 1.0f) {
            uint16_t whole = static_cast<uint16_t>(floorf(g_st.cps_crank_accum));
            g_st.cps_crank_accum -= static_cast<float>(whole);
            g_st.cps_crank_revs = static_cast<uint16_t>(g_st.cps_crank_revs + whole);
            float since_last_ms = (g_st.cps_crank_accum / rps) * 1000.0f;
            uint32_t event_ms = (since_last_ms < static_cast<float>(now_ms))
                ? (now_ms - static_cast<uint32_t>(lroundf(since_last_ms)))
                : now_ms;
            g_st.cps_last_crank_1024s = static_cast<uint16_t>((static_cast<uint64_t>(event_ms) * 1024ULL / 1000ULL) & 0xFFFFU);
        }
    }

    // Accumulate distance (float m) and energy (mechanical kJ -> physiological kcal approx 1:1 kJ:kcal)
    if (power_out > 0) {
        float speed_mps = static_cast<float>(g_st.manual_speed_001kmh) / 360.0f;
        g_st.total_dist_m += speed_mps * dt;
        g_st.total_energy_kj += (static_cast<float>(power_out) * dt) / 1000.0f;
    }

    // 1) FTMS Indoor Bike Data (0x2AD2)
    if (g_chr_ibd && g_chr_ibd->subscribed()) {
        if (g_st.fault_send_truncated_bike) {
            g_st.fault_send_truncated_bike = false;
            uint8_t bad[3] = { 0x44, 0x00, 0x10 };
            g_chr_ibd->writeValue(bad, sizeof(bad));
            Serial.println("{\"event\":\"tx_fault\",\"kind\":\"truncated_bike\"}");
        } else {
            BikeTelemetry t{};
            t.speed_001kmh = g_st.manual_speed_001kmh;
            t.avg_speed_001kmh = g_st.manual_speed_001kmh;
            t.cadence_x2 = cad_x2_out;
            t.avg_cadence_x2 = cad_x2_out;
            t.total_dist_m = static_cast<uint32_t>(g_st.total_dist_m);
            t.resistance_level = static_cast<int16_t>(g_st.target_resistance_01 / 10);
            t.power_w = power_out;
            t.avg_power_w = power_out;
            // Metabolic kcal (~24% efficiency => ~1 kcal per mechanical kJ)
            t.total_kcal = static_cast<uint16_t>(fminf(65535.0f, g_st.total_energy_kj));
            float kcal_hr = fmaxf(0.0f, static_cast<float>(power_out)) * 3.6f;
            t.kcal_per_hr = static_cast<uint16_t>(fminf(65535.0f, kcal_hr));
            t.kcal_per_min = static_cast<uint8_t>(fminf(255.0f, kcal_hr / 60.0f));
            t.hr_bpm = static_cast<uint8_t>(hr_out > 255 ? 255 : hr_out);
            t.met_x10 = 85;
            t.elapsed_s = g_st.elapsed_s;
            t.remaining_s = 0;

            if (g_st.split_ibd) {
                // Deliberate FTMS split-record mode:
                // Packet 1: MoreData=1 (no speed) + Cadence + Power
                uint8_t p1[16];
                size_t n1 = encode_indoor_bike_data(
                    p1, sizeof(p1), IBD_FLAG_MORE_DATA | IBD_FLAG_INST_CADENCE | IBD_FLAG_INST_POWER, t
                );
                if (n1 > 0) g_chr_ibd->writeValue(p1, n1);
                // Packet 2: MoreData=0 (speed present) + HR
                uint8_t p2[16];
                size_t n2 = encode_indoor_bike_data(p2, sizeof(p2), IBD_FLAG_HEART_RATE, t);
                if (n2 > 0) g_chr_ibd->writeValue(p2, n2);
            } else {
                uint8_t pkt[32];
                size_t n = encode_indoor_bike_data(pkt, sizeof(pkt), g_st.ibd_flags, t);
                if (n > 20) {
                    Serial.print("{\"event\":\"warn\",\"msg\":\"ibd_exceeds_default_mtu\",\"len\":");
                    Serial.print(n);
                    Serial.println("}");
                }
                if (n > 0) {
                    g_chr_ibd->writeValue(pkt, n);
                    if (g_st.log_tx) {
                        Serial.print("{\"event\":\"tx_bike\",\"watts\":");
                        Serial.print(power_out);
                        Serial.print(",\"cadence_x2\":");
                        Serial.print(cad_x2_out);
                        Serial.print(",\"hr\":");
                        Serial.print(t.hr_bpm);
                        Serial.print(",\"len\":");
                        Serial.print(n);
                        Serial.println("}");
                    }
                }
            }
        }
    }

    // 2) HRS Heart Rate Measurement (0x2A37)
    if (g_chr_hr && g_chr_hr->subscribed()) {
        if (g_st.fault_send_truncated_hr) {
            g_st.fault_send_truncated_hr = false;
            uint8_t bad[2] = { HRS_FLAG_16BIT, 0x80 };
            g_chr_hr->writeValue(bad, sizeof(bad));
            Serial.println("{\"event\":\"tx_fault\",\"kind\":\"truncated_hr\"}");
        } else {
            uint16_t rr = (hr_out > 30) ? static_cast<uint16_t>((60UL * 1024UL) / hr_out) : 1024;
            uint16_t energy_kj = static_cast<uint16_t>(fminf(65535.0f, g_st.total_energy_kj));
            uint8_t pkt[12];
            size_t n = encode_hr_measurement(pkt, sizeof(pkt), g_st.hrs_flags, hr_out, energy_kj, rr);
            if (n > 0) {
                g_chr_hr->writeValue(pkt, n);
                if (g_st.log_tx) {
                    Serial.print("{\"event\":\"tx_hr\",\"flags\":");
                    Serial.print(g_st.hrs_flags);
                    Serial.print(",\"bpm\":");
                    Serial.print(hr_out);
                    Serial.print(",\"len\":");
                    Serial.print(n);
                    Serial.println("}");
                }
            }
        }
    }

    // 3) CPS Cycling Power Measurement (0x2A63)
    if (g_chr_cps_meas && g_chr_cps_meas->subscribed()) {
        uint16_t cps_flags = CPS_FLAG_PEDAL_BALANCE | CPS_FLAG_PEDAL_BAL_LEFT | CPS_FLAG_CRANK_REV;
        uint8_t pkt[16];
        size_t n = encode_cps_measurement(
            pkt, sizeof(pkt), cps_flags, power_out, 100 /* 50.0% */,
            g_st.cps_crank_revs, g_st.cps_last_crank_1024s
        );
        if (n > 0) {
            g_chr_cps_meas->writeValue(pkt, n);
            if (g_st.log_tx) {
                Serial.print("{\"event\":\"tx_cps\",\"watts\":");
                Serial.print(power_out);
                Serial.print(",\"crank_revs\":");
                Serial.print(g_st.cps_crank_revs);
                Serial.println("}");
            }
        }
    }
}

// ============================================================================
// Serial Command Parser
// ============================================================================

static void handle_serial_line(char* line) {
    size_t len = strlen(line);
    while (len > 0 && (line[len - 1] == '\r' || line[len - 1] == '\n' || line[len - 1] == ' ')) {
        line[--len] = '\0';
    }
    if (len == 0) return;

    char* cmd = strtok(line, " ");
    if (!cmd) return;

    if (strcmp(cmd, "PING") == 0) {
        emit_boot_or_info("pong");
        return;
    }
    if (strcmp(cmd, "INFO") == 0) {
        emit_boot_or_info("info");
        return;
    }
    if (strcmp(cmd, "RESET_STATE") == 0) {
        reset_all_runtime_state();
        if (!g_st.connected && !g_st.advertising) {
            try_start_advertising();
        }
        emit_boot_or_info("state_reset");
        return;
    }
    if (strcmp(cmd, "PROFILE") == 0) {
        char* name = strtok(nullptr, " ");
        if (!name) {
            Serial.println("{\"event\":\"error\",\"msg\":\"missing profile name\"}");
            return;
        }
        for (uint32_t i = 0; i < PROF_COUNT; ++i) {
            if (strcmp(PROFILES[i].key, name) == 0) {
                store_retained_profile(PROFILES[i].id);
                Serial.print("{\"event\":\"rebooting\",\"profile\":\"");
                Serial.print(PROFILES[i].key);
                Serial.println("\"}");
                Serial.flush();
                if (g_st.connected) {
                    BLE.disconnect();
                }
                delay(150);
                NVIC_SystemReset();
                return;
            }
        }
        Serial.println("{\"event\":\"error\",\"msg\":\"unknown profile\"}");
        return;
    }
    if (strcmp(cmd, "SET") == 0) {
        char* key = strtok(nullptr, " ");
        char* val = strtok(nullptr, " ");
        if (!key || !val) {
            Serial.println("{\"event\":\"error\",\"msg\":\"SET requires key value\"}");
            return;
        }
        if (strcmp(key, "POWER") == 0) {
            g_st.manual_power_w = static_cast<int16_t>(atoi(val));
            if (g_st.mode == MODE_MANUAL) g_st.cur_power_w = g_st.manual_power_w;
        } else if (strcmp(key, "CADENCE") == 0) {
            g_st.manual_cadence_x2 = static_cast<uint16_t>(atoi(val));
            if (g_st.mode == MODE_MANUAL) g_st.cur_cadence_rpm = g_st.manual_cadence_x2 * 0.5f;
        } else if (strcmp(key, "HR") == 0) {
            g_st.manual_hr_bpm = static_cast<uint16_t>(atoi(val));
            if (g_st.mode == MODE_MANUAL) g_st.cur_hr_bpm = g_st.manual_hr_bpm;
        } else if (strcmp(key, "SPEED") == 0) {
            g_st.manual_speed_001kmh = static_cast<uint16_t>(atoi(val));
        } else if (strcmp(key, "RATE") == 0) {
            int r = atoi(val);
            if (r < 50 || r > 10000) {
                Serial.println("{\"event\":\"error\",\"msg\":\"RATE out of range (50..10000 ms)\"}");
                return;
            }
            g_st.rate_ms = static_cast<uint16_t>(r);
        } else if (strcmp(key, "MODE") == 0) {
            if (strcmp(val, "manual") == 0) g_st.mode = MODE_MANUAL;
            else if (strcmp(val, "erg_track") == 0) g_st.mode = MODE_ERG_TRACK;
            else if (strcmp(val, "sim_track") == 0) g_st.mode = MODE_SIM_TRACK;
            else { Serial.println("{\"event\":\"error\",\"msg\":\"unknown mode\"}"); return; }
        } else if (strcmp(key, "BIKE_FLAGS") == 0) {
            g_st.ibd_flags = static_cast<uint16_t>(strtoul(val, nullptr, 16));
        } else if (strcmp(key, "SPLIT_IBD") == 0) {
            g_st.split_ibd = (atoi(val) != 0);
        } else if (strcmp(key, "HR_FLAGS") == 0) {
            g_st.hrs_flags = static_cast<uint8_t>(strtoul(val, nullptr, 16));
        } else if (strcmp(key, "LOG_TX") == 0) {
            g_st.log_tx = (atoi(val) != 0);
        } else {
            Serial.println("{\"event\":\"error\",\"msg\":\"unknown SET key\"}");
            return;
        }
        Serial.print("{\"event\":\"ok\",\"set\":\"");
        Serial.print(key);
        Serial.print("\",\"val\":\"");
        Serial.print(val);
        Serial.println("\"}");
        return;
    }
    if (strcmp(cmd, "FAULT") == 0) {
        char* kind = strtok(nullptr, " ");
        if (!kind) {
            Serial.println("{\"event\":\"error\",\"msg\":\"FAULT requires kind\"}");
            return;
        }
        if (strcmp(kind, "CONTROL_LOST") == 0) {
            g_st.has_control = false;
            g_st.running = false;
            uint8_t st[1] = { FTMS_ST_CONTROL_LOST };
            send_ftms_status(st, sizeof(st));
            Serial.println("{\"event\":\"fault_applied\",\"kind\":\"control_lost\"}");
        } else if (strcmp(kind, "DISCONNECT") == 0) {
            Serial.println("{\"event\":\"fault_applied\",\"kind\":\"disconnect\"}");
            Serial.flush();
            BLE.disconnect();
            // ATTClass::disconnect() clears _peers without firing BLEDisconnected; sync state here.
            if (g_st.connected && !BLE.connected()) {
                g_st.connected = false;
                reset_session_control_state();
                digitalWrite(LED_BUILTIN, LOW);
                Serial.print("{\"event\":\"disconnect\",\"central\":\"");
                Serial.print(g_st.central_addr);
                Serial.println("\"}");
                poll_subscriptions();
                try_start_advertising();
            }
        } else if (strcmp(kind, "SILENCE") == 0) {
            char* ms_s = strtok(nullptr, " ");
            uint32_t ms = ms_s ? static_cast<uint32_t>(strtoul(ms_s, nullptr, 10)) : 7000UL;
            g_st.silence_until_ms = millis() + ms;
            Serial.print("{\"event\":\"fault_applied\",\"kind\":\"silence\",\"ms\":");
            Serial.print(ms);
            Serial.println("}");
        } else if (strcmp(kind, "REJECT_OP") == 0) {
            char* op_s = strtok(nullptr, " ");
            char* code_s = strtok(nullptr, " ");
            if (!op_s || !code_s) {
                Serial.println("{\"event\":\"error\",\"msg\":\"REJECT_OP requires op_hex code_hex\"}");
                return;
            }
            g_st.fault_reject_active = true;
            g_st.fault_reject_op = static_cast<uint8_t>(strtoul(op_s, nullptr, 16));
            g_st.fault_reject_code = static_cast<uint8_t>(strtoul(code_s, nullptr, 16));
            Serial.println("{\"event\":\"fault_applied\",\"kind\":\"reject_op\"}");
        } else if (strcmp(kind, "DROP_ACK") == 0) {
            char* cnt_s = strtok(nullptr, " ");
            g_st.fault_drop_acks = cnt_s ? static_cast<uint8_t>(atoi(cnt_s)) : 1;
            Serial.println("{\"event\":\"fault_applied\",\"kind\":\"drop_ack\"}");
        } else if (strcmp(kind, "TRUNCATED_BIKE") == 0) {
            g_st.fault_send_truncated_bike = true;
            Serial.println("{\"event\":\"fault_applied\",\"kind\":\"truncated_bike\"}");
        } else if (strcmp(kind, "TRUNCATED_HR") == 0) {
            g_st.fault_send_truncated_hr = true;
            Serial.println("{\"event\":\"fault_applied\",\"kind\":\"truncated_hr\"}");
        } else if (strcmp(kind, "CLEAR") == 0) {
            g_st.silence_until_ms = 0;
            g_st.fault_reject_active = false;
            g_st.fault_drop_acks = 0;
            g_st.fault_send_truncated_bike = false;
            g_st.fault_send_truncated_hr = false;
            Serial.println("{\"event\":\"fault_applied\",\"kind\":\"clear\"}");
        } else {
            Serial.println("{\"event\":\"error\",\"msg\":\"unknown fault\"}");
        }
        return;
    }
    if (strcmp(cmd, "ADV") == 0) {
        char* onoff = strtok(nullptr, " ");
        if (onoff && strcmp(onoff, "off") == 0) {
            BLE.stopAdvertise();
            g_st.advertising = false;
            g_st.adv_retry_needed = false;
        } else {
            try_start_advertising();
        }
        Serial.print("{\"event\":\"adv\",\"advertising\":");
        Serial.print(g_st.advertising ? "true" : "false");
        Serial.println("}");
        return;
    }

    Serial.println("{\"event\":\"error\",\"msg\":\"unknown command\"}");
}

// ============================================================================
// BLE Setup for Active Profile
// ============================================================================

static void configure_advertising() {
    size_t adv_len = 0;

    // Flags AD structure: LE General Discoverable | BR/EDR Not Supported (3 bytes)
    g_adv_raw[adv_len++] = 2;
    g_adv_raw[adv_len++] = 0x01;
    g_adv_raw[adv_len++] = 0x06;

    // Complete List of 16-bit Service Class UUIDs (AD type 0x03, up to 8 bytes)
    uint16_t uuids[3];
    size_t n_uuids = 0;
    if (g_prof->has_ftms) uuids[n_uuids++] = 0x1826;
    if (g_prof->has_hrs)  uuids[n_uuids++] = 0x180D;
    if (g_prof->has_cps)  uuids[n_uuids++] = 0x1818;

    if (n_uuids > 0) {
        g_adv_raw[adv_len++] = static_cast<uint8_t>(1 + 2 * n_uuids);
        g_adv_raw[adv_len++] = 0x03;
        for (size_t i = 0; i < n_uuids; ++i) {
            put_u16_le(g_adv_raw + adv_len, uuids[i]);
            adv_len += 2;
        }
    }

    // FTMS 1.0 Section 3.1.1 Service Data AD structure (7 bytes):
    // Length=6, Type=0x16, UUID=0x1826 LE, Flags=0x01 (Available), MachineType=0x0020 (Indoor Bike)
    if (g_prof->has_ftms && adv_len + 7 <= sizeof(g_adv_raw)) {
        g_adv_raw[adv_len++] = 0x06;
        g_adv_raw[adv_len++] = 0x16;
        g_adv_raw[adv_len++] = 0x26;
        g_adv_raw[adv_len++] = 0x18;
        g_adv_raw[adv_len++] = 0x01;
        g_adv_raw[adv_len++] = 0x20;
        g_adv_raw[adv_len++] = 0x00;
    }

    // Include Complete Local Name in primary adv packet too if it fits (always in scan response)
    size_t name_len = strlen(g_prof->adv_name);
    if (adv_len + 2 + name_len <= sizeof(g_adv_raw)) {
        g_adv_raw[adv_len++] = static_cast<uint8_t>(1 + name_len);
        g_adv_raw[adv_len++] = 0x09;
        memcpy(g_adv_raw + adv_len, g_prof->adv_name, name_len);
        adv_len += name_len;
    }

    g_adv_data.setRawData(g_adv_raw, adv_len);
    BLE.setAdvertisingData(g_adv_data);

    g_scan_data.setLocalName(g_prof->adv_name);
    BLE.setScanResponseData(g_scan_data);
}

static void setup_gatt_profile() {
    BLE.setDeviceName(g_prof->adv_name);
    BLE.setLocalName(g_prof->adv_name);
    BLE.setEventHandler(BLEConnected, on_ble_connected);
    BLE.setEventHandler(BLEDisconnected, on_ble_disconnected);

    reset_all_runtime_state();

    if (g_prof->has_ftms) {
        g_svc_ftms = new BLEService(UUID_SVC_FTMS);

        uint32_t mach_feats = FTMS_FEAT_CADENCE | FTMS_FEAT_POWER | FTMS_FEAT_EXPENDED_ENERGY | FTMS_FEAT_ELAPSED_TIME;
        if (g_prof->default_ibd_flags & IBD_FLAG_HEART_RATE) mach_feats |= FTMS_FEAT_HEART_RATE;
        if (g_prof->ftms_resistance_range) mach_feats |= FTMS_FEAT_RESISTANCE;
        if (g_prof->ftms_sim) mach_feats |= FTMS_FEAT_INCLINATION;

        uint32_t target_feats = 0;
        if (g_prof->ftms_erg) target_feats |= FTMS_TARGET_POWER;
        if (g_prof->ftms_sim) target_feats |= FTMS_TARGET_BIKE_SIM;
        if (g_prof->ftms_resistance_range) target_feats |= FTMS_TARGET_RESISTANCE;

        uint8_t feat_bytes[8];
        encode_ftms_feature(feat_bytes, mach_feats, target_feats);
        g_chr_ftms_feat = new BLECharacteristic(UUID_CHR_FTMS_FEATURE, BLERead, 8, true);
        g_chr_ftms_feat->writeValue(feat_bytes, sizeof(feat_bytes));
        g_svc_ftms->addCharacteristic(*g_chr_ftms_feat);

        g_chr_ibd = new BLECharacteristic(UUID_CHR_INDOOR_BIKE, BLENotify, 32, false);
        g_svc_ftms->addCharacteristic(*g_chr_ibd);

        if (g_prof->ftms_inclination_range) {
            uint8_t ir[6];
            encode_range_i16(ir, g_prof->min_grade_01pct, g_prof->max_grade_01pct, 1);
            g_chr_incl_rng = new BLECharacteristic(UUID_CHR_INCLINATION_RNG, BLERead, 6, true);
            g_chr_incl_rng->writeValue(ir, sizeof(ir));
            g_svc_ftms->addCharacteristic(*g_chr_incl_rng);
        }

        if (g_prof->ftms_resistance_range) {
            uint8_t rr[6];
            // 0.0..25.0 in 0.1 steps -> fits uint8 Set Target Resistance Level (0..250)
            encode_range_i16(rr, 0, 250, 1);
            g_chr_res_rng = new BLECharacteristic(UUID_CHR_RESISTANCE_RNG, BLERead, 6, true);
            g_chr_res_rng->writeValue(rr, sizeof(rr));
            g_svc_ftms->addCharacteristic(*g_chr_res_rng);
        }

        if (g_prof->ftms_power_range) {
            uint8_t pr[6];
            encode_range_i16(pr, g_prof->min_power, g_prof->max_power, g_prof->power_step);
            g_chr_pwr_rng = new BLECharacteristic(UUID_CHR_POWER_RNG, BLERead, 6, true);
            g_chr_pwr_rng->writeValue(pr, sizeof(pr));
            g_svc_ftms->addCharacteristic(*g_chr_pwr_rng);
        }

        if (g_prof->ftms_control_point) {
            g_chr_ftms_ctrl = new BLECharacteristic(UUID_CHR_FTMS_CONTROL, BLEWrite | BLEIndicate, 18, false);
            g_chr_ftms_ctrl->setEventHandler(BLEWritten, on_ftms_ctrl_written);
            g_svc_ftms->addCharacteristic(*g_chr_ftms_ctrl);
        }

        if (g_prof->ftms_status) {
            g_chr_ftms_status = new BLECharacteristic(UUID_CHR_FTMS_STATUS, BLENotify, 8, false);
            g_svc_ftms->addCharacteristic(*g_chr_ftms_status);
        }

        BLE.addService(*g_svc_ftms);
    }

    if (g_prof->has_hrs) {
        g_svc_hrs = new BLEService(UUID_SVC_HRS);
        g_chr_hr = new BLECharacteristic(UUID_CHR_HR_MEASUREMENT, BLENotify, 16, false);
        g_svc_hrs->addCharacteristic(*g_chr_hr);

        uint8_t loc = 0x01; // Chest
        g_chr_hr_loc = new BLECharacteristic(UUID_CHR_HR_LOCATION, BLERead, 1, true);
        g_chr_hr_loc->writeValue(&loc, 1);
        g_svc_hrs->addCharacteristic(*g_chr_hr_loc);

        // Mandatory when Energy Expended is supported (HRS 1.0 Table 3.1)
        g_chr_hr_ctrl = new BLECharacteristic(UUID_CHR_HR_CONTROL, BLEWrite, 1, false);
        g_chr_hr_ctrl->setEventHandler(BLEWritten, on_hr_ctrl_written);
        g_svc_hrs->addCharacteristic(*g_chr_hr_ctrl);

        BLE.addService(*g_svc_hrs);
    }

    if (g_prof->has_cps) {
        g_svc_cps = new BLEService(UUID_SVC_CPS);
        g_chr_cps_meas = new BLECharacteristic(UUID_CHR_CPS_MEASUREMENT, BLENotify, 20, false);
        g_svc_cps->addCharacteristic(*g_chr_cps_meas);

        uint8_t feat[4];
        put_u32_le(feat, CPS_FEAT_PEDAL_BALANCE | CPS_FEAT_CRANK_REV);
        g_chr_cps_feat = new BLECharacteristic(UUID_CHR_CPS_FEATURE, BLERead, 4, true);
        g_chr_cps_feat->writeValue(feat, sizeof(feat));
        g_svc_cps->addCharacteristic(*g_chr_cps_feat);

        uint8_t loc = 0x0D; // Rear Hub
        g_chr_cps_loc = new BLECharacteristic(UUID_CHR_CPS_LOCATION, BLERead, 1, true);
        g_chr_cps_loc->writeValue(&loc, 1);
        g_svc_cps->addCharacteristic(*g_chr_cps_loc);

        BLE.addService(*g_svc_cps);
    }

    configure_advertising();
    try_start_advertising();
}

// ============================================================================
// Arduino Entry Points
// ============================================================================

void setup() {
    pinMode(LED_BUILTIN, OUTPUT);
    digitalWrite(LED_BUILTIN, LOW);

    Serial.begin(115200);
    uint32_t t0 = millis();
    while (!Serial && (millis() - t0) < 2000) {
        delay(10);
    }

    ProfileId pid = load_retained_profile();
    g_prof = &PROFILES[pid];

    if (!BLE.begin()) {
        Serial.println("{\"event\":\"fatal\",\"msg\":\"BLE.begin failed\"}");
        while (true) {
            digitalWrite(LED_BUILTIN, HIGH);
            delay(200);
            digitalWrite(LED_BUILTIN, LOW);
            delay(200);
        }
    }

    g_mac_addr = BLE.address();
    setup_gatt_profile();
    emit_boot_or_info("boot");
}

void loop() {
    BLE.poll();

    // Fallback sync if ArduinoBLE dropped connection without invoking BLEDisconnected callback
    if (g_st.connected && !BLE.connected()) {
        g_st.connected = false;
        reset_session_control_state();
        digitalWrite(LED_BUILTIN, LOW);
        Serial.print("{\"event\":\"disconnect\",\"central\":\"");
        Serial.print(g_st.central_addr);
        Serial.println("\"}");
        poll_subscriptions();
        try_start_advertising();
    }

    uint32_t now_ms = millis();

    // Retry advertising if a post-disconnect restart failed transiently
    if (!g_st.connected && g_st.adv_retry_needed &&
        static_cast<int32_t>(now_ms - g_st.adv_next_retry_ms) >= 0) {
        try_start_advertising();
    }

    if (g_hr_reset_energy_req) {
        g_hr_reset_energy_req = false;
        g_st.total_energy_kj = 0.0f;
        Serial.println("{\"event\":\"hr_ctrl\",\"action\":\"reset_energy\"}");
    }

    if (g_ctrl_q_overflow) {
        g_ctrl_q_overflow = false;
        Serial.println("{\"event\":\"warn\",\"msg\":\"ftms_ctrl_queue_overflow\"}");
    }

    while (g_ctrl_q_tail != g_ctrl_q_head) {
        CtrlWriteMsg msg = g_ctrl_q[g_ctrl_q_tail];
        g_ctrl_q_tail = (g_ctrl_q_tail + 1) % CTRL_Q_CAP;
        handle_ftms_control_write(msg.data, msg.len);
    }

    if (g_st.connected) {
        poll_subscriptions();
        if (now_ms - g_last_tx_ms >= g_st.rate_ms) {
            g_last_tx_ms = now_ms;
            update_telemetry_and_notify(now_ms);
        }
    }

    // Drain USB serial commands safely (discard oversized lines with error)
    while (Serial.available() > 0) {
        char c = static_cast<char>(Serial.read());
        if (c == '\n') {
            if (g_serial_overflow) {
                Serial.println("{\"event\":\"error\",\"msg\":\"serial line too long\"}");
            } else {
                g_serial_buf[g_serial_len] = '\0';
                handle_serial_line(g_serial_buf);
            }
            g_serial_len = 0;
            g_serial_overflow = false;
        } else if (c != '\r') {
            if (g_serial_len + 1 < sizeof(g_serial_buf)) {
                g_serial_buf[g_serial_len++] = c;
            } else {
                g_serial_overflow = true;
            }
        }
    }
}
