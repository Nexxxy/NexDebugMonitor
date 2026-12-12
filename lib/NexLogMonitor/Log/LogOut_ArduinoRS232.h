//
// Created by Nexxy on 21.06.2021.
//

#ifndef UNTITLED_LOGOUT_ARDUINORS232_H
#define UNTITLED_LOGOUT_ARDUINORS232_H

#include "LogOutInterface.h"
#include <Arduino.h>
// #include <SoftwareSerial.h> #TODO Implement SWSerial
#include "LogTypes.h"

namespace Log {

    class LogOut_ArduinoRS232 : public LogOutInterface
    {
    private:
        HardwareSerial* hwSerialHandle;
    public:
        LogOut_ArduinoRS232(HardwareSerial* );
        ~LogOut_ArduinoRS232();

        void setColor(color_t);
        void print(const char* str);
        void newLine();

    }; // class

} // namespace


#endif //UNTITLED_LOGOUT_ARDUINORS232_H
