//
// Created by Nexxy on 21.06.2021.
//

#ifndef UNTITLED_LOGOUTINTERFACE_H
#define UNTITLED_LOGOUTINTERFACE_H

#if defined(__ARDUINO__) || defined(__ESP32__)
    #include <Arduino.h>
#endif


#include "LogTypes.h"


namespace  Log
{
    class LogOutInterface
    {
        public:
            LogOutInterface();
            virtual ~LogOutInterface() = 0;


            virtual void setColor(color_t) = 0;
            virtual void print(const char* str) = 0;
            virtual void newLine() = 0;

        private:
    }; // class
} // namespace
#endif //UNTITLED_LOGOUTINTERFACE_H
