//
// Created by Nexxy on 21.06.2021.
//

#ifndef UNTITLED_LOGOUT_ESP32_H
#define UNTITLED_LOGOUT_ESP32_H

#include <Arduino.h>
#include "LogOutInterface.h"
#include <SoftwareSerial.h>
#include "LogTypes.h"

namespace Log {

    class LogOut_ESP32 : public LogOutInterface
    {
    private:
        HardwareSerial* hwSerialHandle;
    public:
        LogOut_ESP32(HardwareSerial* );
        ~LogOut_ESP32();

        void setColor(color_t);
        void print(const char* str);
        void newLine();

    }; // class

} // namespace


#endif
