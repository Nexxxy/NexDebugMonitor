// Host stub of ESP-IDF esp_system.h for the loopback test of the NexLogMonitor lib:
// esp_reset_reason() returns the value the test program sets with hostSetResetReason().
#ifndef DBGMON_HOST_ESP_SYSTEM_H
#define DBGMON_HOST_ESP_SYSTEM_H

// values and order as in ESP-IDF 4.4
typedef enum {
    ESP_RST_UNKNOWN,
    ESP_RST_POWERON,
    ESP_RST_EXT,
    ESP_RST_SW,
    ESP_RST_PANIC,
    ESP_RST_INT_WDT,
    ESP_RST_TASK_WDT,
    ESP_RST_WDT,
    ESP_RST_DEEPSLEEP,
    ESP_RST_BROWNOUT,
    ESP_RST_SDIO,
} esp_reset_reason_t;

inline esp_reset_reason_t g_hostResetReason = ESP_RST_POWERON;

inline esp_reset_reason_t esp_reset_reason(void) { return g_hostResetReason; }

inline void hostSetResetReason(esp_reset_reason_t reason) { g_hostResetReason = reason; }

#endif  // DBGMON_HOST_ESP_SYSTEM_H
