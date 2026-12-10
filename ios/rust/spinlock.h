// C interface of ios/rust (libspinlock_ios.a). See src/lib.rs for what each call does.
// Calls that can fail return -1 or NULL; spin_last_error() then says why.
#pragma once
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

typedef struct SpinSession SpinSession;

const char *spin_last_error(void);
void spin_free_string(char *s);
char *spin_courses(void);
SpinSession *spin_open(const char *data_dir, const char *course, int64_t seed);
int32_t spin_use_intervals(SpinSession *s, double ftp);
int32_t spin_use_workout(SpinSession *s, double ftp, const char *name, const char *labels, const double *numbers, size_t count);
char *spin_workout_labels(SpinSession *s);
int64_t spin_workout_numbers(SpinSession *s, double *out, size_t room);
char *spin_route_name(SpinSession *s);
int32_t spin_route_info(SpinSession *s, double *out);
int32_t spin_elevations(SpinSession *s, double *out, size_t count);
int32_t spin_position(SpinSession *s, double distance, double *out);
int32_t spin_set_ride(SpinSession *s, double elapsed, double distance, double gain, double watts, double cadence, double hr);
int32_t spin_stop(SpinSession *s);
int32_t spin_tick_demo(SpinSession *s, double seconds, double mass, double cda);
int32_t spin_tick_live(SpinSession *s, double seconds, double mass, double cda, double watts, double cadence, double hr);
int32_t spin_render(SpinSession *s, bool paused, int32_t width, int32_t rows, uint32_t *out, size_t room);
int32_t spin_stats(SpinSession *s, double *out);
char *spin_step_label(SpinSession *s);
void spin_close(SpinSession *s);
