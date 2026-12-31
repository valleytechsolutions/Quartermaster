set(relay_sources)
if(CONFIG_QM_ADSBEE_RELAY)
    list(APPEND relay_sources adapter.c record.c air.c radio.c wire.c proto.c observation_clock.c)
endif()
idf_component_register(
    SRCS ${relay_sources}
    INCLUDE_DIRS include .
    PRIV_REQUIRES esp_wifi esp_event nvs_flash esp_timer mbedtls esp_ringbuf esp_app_format)
