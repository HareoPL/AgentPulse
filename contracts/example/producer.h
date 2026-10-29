/* PRZYKŁAD producenta (firmware C) dla contracts/example-fields.json — usuń po zbudowaniu własnych kontraktów.
 * Test parzystości czyta ten plik wyrażeniem regularnym: makro FIELD_<NAZWA>_ID oraz FIELD_<NAZWA>_SIZE
 * muszą zgadzać się z kontraktem. Nowe pole bez wpisu w kontrakcie = czerwony test. */
#ifndef EXAMPLE_PRODUCER_H
#define EXAMPLE_PRODUCER_H

#define FIELD_EXTERNAL_VOLTAGE_ID    66     /* mV, 2 B */
#define FIELD_EXTERNAL_VOLTAGE_SIZE  2

#define FIELD_FUEL_LEVEL_ID          84     /* decylitry, 2 B */
#define FIELD_FUEL_LEVEL_SIZE        2

#define FIELD_DOOR_MASK_ID           30001  /* maska bitowa drzwi, 1 B */
#define FIELD_DOOR_MASK_SIZE         1

#endif
