from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

SensorStatus = Literal["ok", "unavailable", "read_error"]


class TelemetryCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Generate once per telemetry sample and reuse unchanged on network retries.
    device_event_id: UUID
    reported_at: datetime | None = None
    firmware_version: str | None = Field(default=None, max_length=40)

    dht22_status: SensorStatus
    dht22_measured_at: datetime | None = None
    temperature_c: float | None = Field(default=None, ge=-40, le=80, allow_inf_nan=False)
    humidity_percent: float | None = Field(default=None, ge=0, le=100, allow_inf_nan=False)

    mpu6050_status: SensorStatus
    mpu6050_measured_at: datetime | None = None
    accel_x_mps2: float | None = Field(default=None, allow_inf_nan=False)
    accel_y_mps2: float | None = Field(default=None, allow_inf_nan=False)
    accel_z_mps2: float | None = Field(default=None, allow_inf_nan=False)
    gyro_x_rad_s: float | None = Field(default=None, allow_inf_nan=False)
    gyro_y_rad_s: float | None = Field(default=None, allow_inf_nan=False)
    gyro_z_rad_s: float | None = Field(default=None, allow_inf_nan=False)

    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_sensor_groups(self) -> "TelemetryCreate":
        dht_values = (self.dht22_measured_at, self.temperature_c, self.humidity_percent)
        if self.dht22_status == "ok":
            if any(value is None for value in dht_values):
                raise ValueError("DHT22 status 'ok' requires timestamp, temperature and humidity")
        elif any(value is not None for value in dht_values):
            raise ValueError("DHT22 values and timestamp must be null unless status is 'ok'")

        mpu_values = (
            self.mpu6050_measured_at,
            self.accel_x_mps2,
            self.accel_y_mps2,
            self.accel_z_mps2,
            self.gyro_x_rad_s,
            self.gyro_y_rad_s,
            self.gyro_z_rad_s,
        )
        if self.mpu6050_status == "ok":
            if any(value is None for value in mpu_values):
                raise ValueError("MPU6050 status 'ok' requires timestamp and all six axis values")
        elif any(value is not None for value in mpu_values):
            raise ValueError("MPU6050 values and timestamp must be null unless status is 'ok'")

        return self


class TelemetryResponse(BaseModel):
    status: Literal["accepted", "duplicate"]
    reading_id: int
    received_at: datetime
