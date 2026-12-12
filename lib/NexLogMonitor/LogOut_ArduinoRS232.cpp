//
// Created by Nexxy on 21.06.2021.
//

#include "Log/LogOut_ArduinoRS232.h"

using namespace Log;

LogOut_ArduinoRS232::LogOut_ArduinoRS232(HardwareSerial *hwHandle)
{
    // STUB
    this->hwSerialHandle = hwHandle;
}

LogOut_ArduinoRS232::~LogOut_ArduinoRS232()
{
}

void LogOut_ArduinoRS232::setColor(color_t color)
{
    char x;
    switch (color) {
        case BLACK:  x = '0'; break;
        case RED:    x = '1'; break;
        case GREEN:  x = '2'; break;
        case YELLOW: x = '3'; break;
        case BLUE  : x = '4'; break;
        case LILA  : x = '5'; break;
        case CYAN  : x = '6'; break;
        case WHITE  : x = '7'; break;
        case STD   : x = '9'; break;
    }

    this->hwSerialHandle->print("\033[0;3");
    this->hwSerialHandle->print(x);
    this->hwSerialHandle->print("m");
}

void LogOut_ArduinoRS232::print(const char* str)
{
    this->hwSerialHandle->print(str);
}

void LogOut_ArduinoRS232::newLine()
{
    this->hwSerialHandle->println("");
}


