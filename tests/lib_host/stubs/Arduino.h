// Host stub of the Arduino API for the loopback test of the NexLogMonitor lib
// (tests/test_lib_loopback.py). Only what the lib core (Log.h, Log.cpp,
// LogOutInterface.*) and the ESP32 adapter (LogOut_ESP32.*) use.
//
// - millis() returns a value the test program sets with hostSetMillis().
// - HardwareSerial writes the raw bytes to stdout (the test program switches
//   stdout to binary mode); println() ends with "\r\n" like the Arduino core.
// - String formats numbers like the ESP32 Arduino core (float/double with
//   2 decimal places).
#ifndef DBGMON_HOST_ARDUINO_H
#define DBGMON_HOST_ARDUINO_H

#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include <string>

// ---------------------------------------------------------------- millis()

inline unsigned long g_hostMillis = 0;

inline unsigned long millis() { return g_hostMillis; }

inline void hostSetMillis(unsigned long ms) { g_hostMillis = ms; }

// ---------------------------------------------------------------- String

class String
{
public:
    String() {}
    String(const char* s) : s_(s != nullptr ? s : "") {}
    String(const String&) = default;
    String& operator=(const String&) = default;
    String& operator=(const char* s)
    {
        s_ = (s != nullptr ? s : "");
        return *this;
    }

    explicit String(char c) : s_(1, c) {}
    explicit String(int v) : s_(fmt("%d", v)) {}
    explicit String(unsigned int v) : s_(fmt("%u", v)) {}
    explicit String(long v) : s_(fmt("%ld", v)) {}
    explicit String(unsigned long v) : s_(fmt("%lu", v)) {}
    explicit String(long long v) : s_(fmt("%lld", v)) {}
    explicit String(unsigned long long v) : s_(fmt("%llu", v)) {}
    explicit String(float v, unsigned char decimals = 2) : s_(fmtFloat(v, decimals)) {}
    explicit String(double v, unsigned char decimals = 2) : s_(fmtFloat(v, decimals)) {}

    const char* c_str() const { return s_.c_str(); }
    unsigned int length() const { return (unsigned int)s_.size(); }

    bool concat(const String& s) { s_ += s.s_; return true; }
    bool concat(const char* s) { if (s != nullptr) s_ += s; return true; }
    bool concat(char c) { s_ += c; return true; }
    bool concat(int v) { return concat(String(v)); }
    bool concat(unsigned int v) { return concat(String(v)); }
    bool concat(long v) { return concat(String(v)); }
    bool concat(unsigned long v) { return concat(String(v)); }

    String& operator+=(const String& s) { concat(s); return *this; }
    String& operator+=(const char* s) { concat(s); return *this; }
    bool operator==(const char* s) const { return s_ == (s != nullptr ? s : ""); }

private:
    std::string s_;

    template <typename T>
    static std::string fmt(const char* format, T v)
    {
        char buf[32];
        snprintf(buf, sizeof(buf), format, v);
        return buf;
    }

    // like dtostrf(v, decimals + 2, decimals, buf) in the ESP32 core
    static std::string fmtFloat(double v, unsigned char decimals)
    {
        char buf[64];
        snprintf(buf, sizeof(buf), "%*.*f", decimals + 2, (int)decimals, v);
        return buf;
    }
};

// ---------------------------------------------------------------- Print, HardwareSerial

class Print
{
public:
    virtual ~Print() {}
    virtual size_t write(const uint8_t* data, size_t size) = 0;

    size_t write(uint8_t c) { return write(&c, 1); }
    size_t print(const char* s) { return s != nullptr ? write((const uint8_t*)s, strlen(s)) : 0; }
    size_t print(char c) { return write((uint8_t)c); }
    size_t print(const String& s) { return print(s.c_str()); }
    size_t println() { return print("\r\n"); }
    size_t println(const char* s) { return print(s) + println(); }
    size_t println(const String& s) { return print(s) + println(); }
};

class HardwareSerial : public Print
{
public:
    void begin(unsigned long baud) { baud_ = baud; }
    void flush() { fflush(stdout); }
    size_t write(const uint8_t* data, size_t size) override { return fwrite(data, 1, size, stdout); }
    using Print::write;

private:
    unsigned long baud_ = 0;
};

inline HardwareSerial Serial;

#endif  // DBGMON_HOST_ARDUINO_H
