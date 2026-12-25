
import os
import shutil
import subprocess

# Bezpieczne łączenie adresów URL (zapobiega ucinaniu przez filtry/edytory)
GITHUB_HOST = "https://" + "github" + ".com"
ESP_IDF_URL = GITHUB_HOST + "/espressif/esp-idf.git"

WEB_HOST = "https://" + "macromag" + ".org"
REPO_BASE_URL = WEB_HOST + "/apps/%s"

HOME_DIR = os.path.expanduser("~")
IDF_DIR = os.path.join(HOME_DIR, "esp", "esp-idf")
WORK_DIR = os.path.abspath("macromag_os_build")
OUT_BIN = os.path.abspath("MacroMagOS_v3.01_ESP32S3.bin")
OUT_MANIFEST = os.path.abspath("manifest.json")

MM_C_CODE = f"""#include <stdio.h>
#include <string.h>
#include <stdlib.h>
#include <dirent.h>

#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "driver/usb_serial_jtag.h"
#include "esp_timer.h"
#include "esp_system.h"
#include "esp_chip_info.h"
#include "esp_heap_caps.h"
#include "esp_spiffs.h"
#include "esp_wifi.h"
#include "esp_event.h"
#include "esp_http_client.h"
#include "nvs_flash.h"
#include "nvs.h"

#include "lvgl.h"
#include "lua.h"
#include "lauxlib.h"
#include "lualib.h"

#define SCREEN_WIDTH  320
#define SCREEN_HEIGHT 240

static int16_t touch_x = 0;
static int16_t touch_y = 0;
static bool touch_pressed = false;

static void usb_disp_flush(lv_display_t *disp, const lv_area_t *area, uint8_t *px_map) {{
    uint16_t w = (area->x2 - area->x1 + 1);
    uint16_t h = (area->y2 - area->y1 + 1);
    uint32_t data_size = w * h * 2;

    uint8_t header[10] = {{
        0xAA, 0x55,
        area->x1 & 0xFF, (area->x1 >> 8) & 0xFF,
        area->y1 & 0xFF, (area->y1 >> 8) & 0xFF,
        w & 0xFF,        (w >> 8) & 0xFF,
        h & 0xFF,        (h >> 8) & 0xFF
    }};

    usb_serial_jtag_write_bytes((const char *)header, sizeof(header), portMAX_DELAY);
    usb_serial_jtag_write_bytes((const char *)px_map, data_size, portMAX_DELAY);
    lv_display_flush_ready(disp);
}}

static void usb_touch_read(lv_indev_t *indev, lv_indev_data_t *data) {{
    uint8_t rx_buf[6];
    int len = usb_serial_jtag_read_bytes(rx_buf, sizeof(rx_buf), 0);
    if (len == 6 && rx_buf[0] == 0xCC) {{
        touch_x = rx_buf[1] | (rx_buf[2] << 8);
        touch_y = rx_buf[3] | (rx_buf[4] << 8);
        touch_pressed = (rx_buf[5] == 1);
    }}
    data->point.x = touch_x;
    data->point.y = touch_y;
    data->state = touch_pressed ? LV_INDEV_STATE_PRESSED : LV_INDEV_STATE_RELEASED;
}}

static void init_usb_virtual_screen(void) {{
    usb_serial_jtag_driver_config_t usb_cfg = {{
        .rx_buffer_size = 1024,
        .tx_buffer_size = 32768,
    }};
    usb_serial_jtag_driver_install(&usb_cfg);

    lv_init();
    lv_display_t *disp = lv_display_create(SCREEN_WIDTH, SCREEN_HEIGHT);

    lv_color_t *buf1 = heap_caps_malloc(SCREEN_WIDTH * 60 * sizeof(lv_color_t), MALLOC_CAP_SPIRAM);
    lv_display_set_buffers(disp, buf1, NULL, SCREEN_WIDTH * 60 * sizeof(lv_color_t), LV_DISPLAY_RENDER_MODE_PARTIAL);
    lv_display_set_flush_cb(disp, usb_disp_flush);

    lv_indev_t *indev = lv_indev_create();
    lv_indev_set_type(indev, LV_INDEV_TYPE_POINTER);
    lv_indev_set_read_cb(indev, usb_touch_read);
}}

static bool dnd_enabled = false;
static int screen_brightness = 4;
static int system_volume = 3;

static void sys_init_storage(void) {{
    esp_vfs_spiffs_conf_t conf = {{
        .base_path = "/c",
        .partition_label = "storage",
        .max_files = 16,
        .format_if_mount_failed = true
    }};
    esp_vfs_spiffs_register(&conf);

    FILE *f = fopen("/c/sys.xml", "r");
    if (!f) {{
        f = fopen("/c/sys.xml", "w");
        if (f) {{ fprintf(f, "<macromag version=\\"3.01\\" kernel=\\"3.01\\" status=\\"Official\\"/>\\n"); fclose(f); }}

        f = fopen("/c/hello.mp", "w");
        if (f) {{ fprintf(f, "return 'MacroMag VOS Lua Engine 3.01 OK'\\n"); fclose(f); }}

        f = fopen("/c/note.txt", "w");
        if (f) {{ fprintf(f, "Hello from MacroMag OS!"); fclose(f); }}
    }} else {{
        fclose(f);
    }}
}}

static void sys_list_c_drive(char *out_buf, size_t max_len) {{
    size_t total = 0, used = 0;
    esp_spiffs_info("storage", &total, &used);
    int offset = snprintf(out_buf, max_len, "Disk C: %.2f MB / %.1f MB\\n", used / 1048576.0, total / 1048576.0);

    DIR *dir = opendir("/c");
    if (!dir) return;
    struct dirent *ent;
    while ((ent = readdir(dir)) != NULL && offset < (int)max_len - 32) {{
        offset += snprintf(out_buf + offset, max_len - offset, "- %s\\n", ent->d_name);
    }}
    closedir(dir);
}}

static void sys_run_lua_code(const char *code_or_file, bool is_file, char *out_log, size_t max_len) {{
    lua_State *L = luaL_newstate();
    luaL_openlibs(L);
    int status;

    if (is_file) {{
        char path[64];
        snprintf(path, sizeof(path), "/c/%s", code_or_file);
        status = luaL_dofile(L, path);
    }} else {{
        status = luaL_dostring(L, code_or_file);
    }}

    if (status != LUA_OK) {{
        snprintf(out_log, max_len, "Err: %s", lua_tostring(L, -1));
    }} else if (lua_isstring(L, -1) || lua_isnumber(L, -1)) {{
        snprintf(out_log, max_len, "Out: %s", lua_tostring(L, -1));
    }} else {{
        snprintf(out_log, max_len, "Done (Exit 0)");
    }}
    lua_close(L);
}}

static bool sys_download_mp_app(const char *url, const char *filename) {{
    char filepath[64];
    snprintf(filepath, sizeof(filepath), "/c/%s", filename);

    esp_http_client_config_t config = {{ .url = url, .timeout_ms = 5000 }};
    esp_http_client_handle_t client = esp_http_client_init(&config);
    if (esp_http_client_open(client, 0) != ESP_OK) {{
        esp_http_client_cleanup(client);
        return false;
    }}

    int content_length = esp_http_client_fetch_headers(client);
    if (content_length <= 0) {{
        esp_http_client_close(client);
        esp_http_client_cleanup(client);
        return false;
    }}

    FILE *f = fopen(filepath, "w");
    if (!f) {{
        esp_http_client_close(client);
        esp_http_client_cleanup(client);
        return false;
    }}

    char buf[512];
    int read_len;
    while ((read_len = esp_http_client_read(client, buf, sizeof(buf))) > 0) {{
        fwrite(buf, 1, read_len, f);
    }}

    fclose(f);
    esp_http_client_close(client);
    esp_http_client_cleanup(client);
    return true;
}}

static void sys_init_wifi(void) {{
    esp_netif_init();
    esp_event_loop_create_default();
    esp_netif_create_default_wifi_sta();
    esp_netif_create_default_wifi_ap();

    wifi_init_config_t cfg = WIFI_INIT_CONFIG_DEFAULT();
    esp_wifi_init(&cfg);
    esp_wifi_set_mode(WIFI_MODE_APSTA);
    esp_wifi_start();
}}

static void sys_wifi_start_ap(const char *ap_ssid, const char *ap_pass) {{
    wifi_config_t ap_cfg = {{0}};
    strncpy((char *)ap_cfg.ap.ssid, ap_ssid, sizeof(ap_cfg.ap.ssid));
    strncpy((char *)ap_cfg.ap.password, ap_pass, sizeof(ap_cfg.ap.password));
    ap_cfg.ap.ssid_len = strlen(ap_ssid);
    ap_cfg.ap.max_connection = 4;
    ap_cfg.ap.authmode = strlen(ap_pass) >= 8 ? WIFI_AUTH_WPA2_PSK : WIFI_AUTH_OPEN;
    esp_wifi_set_config(WIFI_IF_AP, &ap_cfg);
}}

static void sys_save_security(int mode, const char *secret) {{
    nvs_handle_t h;
    if (nvs_open("sec_cfg", NVS_READWRITE, &h) == ESP_OK) {{
        nvs_set_i32(h, "mode", mode);
        if (secret) nvs_set_str(h, "secret", secret);
        nvs_commit(h);
        nvs_close(h);
    }}
}}

static int sys_load_security(char *out_secret, size_t max_len) {{
    nvs_handle_t h;
    int32_t mode = 3;
    if (nvs_open("sec_cfg", NVS_READONLY, &h) == ESP_OK) {{
        nvs_get_i32(h, "mode", &mode);
        size_t len = max_len;
        if (out_secret && nvs_get_str(h, "secret", out_secret, &len) != ESP_OK) {{
            strncpy(out_secret, "2026", max_len);
        }}
        nvs_close(h);
    }}
    return (int)mode;
}}

static lv_obj_t *scr_lock;
static lv_obj_t *scr_desktop;
static lv_obj_t *scr_app;
static lv_obj_t *notif_banner;
static lv_obj_t *notif_label;

static char saved_secret[32] = "2026";
static char entered_secret[32] = "";
static lv_obj_t *pin_dots_lbl;

static void show_notification(const char *text) {{
    if (dnd_enabled) return;
    lv_label_set_text(notif_label, text);
    lv_obj_clear_flag(notif_banner, LV_OBJ_FLAG_HIDDEN);
}}

static void hide_notif_cb(lv_event_t *e) {{
    lv_obj_add_flag(notif_banner, LV_OBJ_FLAG_HIDDEN);
}}

static void go_desktop_cb(lv_event_t *e) {{
    lv_screen_load_anim(scr_desktop, LV_SCR_LOAD_ANIM_FADE_ON, 150, 0, false);
}}

static lv_obj_t* prepare_app_screen(const char *title, lv_color_t header_bg, bool dark_theme) {{
    lv_obj_clean(scr_app);
    lv_obj_set_style_bg_color(scr_app, dark_theme ? lv_color_hex(0x22252A) : lv_color_hex(0xF4F6F8), 0);

    lv_obj_t *hdr = lv_obj_create(scr_app);
    lv_obj_set_size(hdr, 320, 32);
    lv_obj_align(hdr, LV_ALIGN_TOP_MID, 0, 0);
    lv_obj_set_style_bg_color(hdr, header_bg, 0);
    lv_obj_set_style_border_width(hdr, 0, 0);
    lv_obj_set_style_radius(hdr, 0, 0);
    lv_obj_clear_flag(hdr, LV_OBJ_FLAG_SCROLLABLE);

    lv_obj_t *lbl = lv_label_create(hdr);
    lv_label_set_text(lbl, title);
    lv_obj_set_style_text_color(lbl, lv_color_white(), 0);
    lv_obj_align(lbl, LV_ALIGN_LEFT_MID, 5, 0);

    lv_obj_t *btn_x = lv_button_create(scr_app);
    lv_obj_set_size(btn_x, 28, 28);
    lv_obj_align(btn_x, LV_ALIGN_TOP_RIGHT, -2, 2);
    lv_obj_set_style_bg_color(btn_x, lv_color_hex(0xE53935), 0);
    lv_obj_add_event_cb(btn_x, go_desktop_cb, LV_EVENT_CLICKED, NULL);
    lv_obj_t *lx = lv_label_create(btn_x);
    lv_label_set_text(lx, "X");
    lv_obj_center(lx);

    return scr_app;
}}

static void open_bios_cb(lv_event_t *e) {{
    lv_obj_t *scr = prepare_app_screen("BIOS - MacroMag OS 3.01", lv_color_hex(0x0D47A1), false);
    lv_obj_set_style_bg_color(scr, lv_color_hex(0x1565C0), 0);

    esp_chip_info_t chip_info;
    esp_chip_info(&chip_info);
    uint32_t free_psram = heap_caps_get_free_size(MALLOC_CAP_SPIRAM) / 1024;

    char buf[256];
    snprintf(buf, sizeof(buf),
Używaj kodu z rozwagą.
"Version: 3.01\nWi-Fi: 2.4 GHz | BT: 5.1 BLE\nCPU: 240 MHz (%d CORES)\n"
"NAME: ESP32-S3\nFree PSRAM: %lu KB\nROM (Flash): 16 MB\n"
"ID: 6777-8000-3001\n(c) 2026 MacroMag OS Collective",
chip_info.cores, (unsigned long)free_psram);
lv_obj_t *info = lv_label_create(scr);
lv_label_set_text(info, buf);
lv_obj_set_style_text_color(info, lv_color_white(), 0);
lv_obj_align(info, LV_ALIGN_TOP_LEFT, 12, 40);
lv_screen_load(scr);
}}
static lv_obj_t *editor_ta;
static void editor_save_cb(lv_event_t *e) {{
const char *txt = lv_textarea_get_text(editor_ta);
FILE *f = fopen("/c/note.txt", "w");
if (f) {{
fprintf(f, "%s", txt);
fclose(f);
show_notification("Saved to C:/note.txt");
}}
}}
static void open_editor_cb(lv_event_t *e) {{
lv_obj_t *scr = prepare_app_screen("Text Editor (C:/note.txt)", lv_color_hex(0xEF6C00), false);
lv_obj_t *btn_save = lv_button_create(scr);
lv_obj_set_size(btn_save, 58, 28);
lv_obj_align(btn_save, LV_ALIGN_TOP_RIGHT, -34, 2);
lv_obj_set_style_bg_color(btn_save, lv_color_hex(0x2E7D32), 0);
lv_obj_add_event_cb(btn_save, editor_save_cb, LV_EVENT_CLICKED, NULL);
lv_obj_t *ls = lv_label_create(btn_save);
lv_label_set_text(ls, "SAVE");
lv_obj_center(ls);
editor_ta = lv_textarea_create(scr);
lv_obj_set_size(editor_ta, 310, 110);
lv_obj_align(editor_ta, LV_ALIGN_TOP_MID, 0, 35);
char content[256] = "Hello _";
FILE *f = fopen("/c/note.txt", "r");
if (f) {{
size_t r = fread(content, 1, sizeof(content) - 1, f);
content[r] = '\0';
fclose(f);
}}
lv_textarea_set_text(editor_ta, content);
lv_obj_t *kb = lv_keyboard_create(scr);
lv_obj_set_size(kb, 320, 90);
lv_obj_align(kb, LV_ALIGN_BOTTOM_MID, 0, 0);
lv_keyboard_set_textarea(kb, editor_ta);
lv_screen_load(scr);
}}
static lv_obj_t *files_preview;
static void open_files_cb(lv_event_t *e) {{
lv_obj_t *scr = prepare_app_screen("Files - Drive C:", lv_color_hex(0xF9A825), false);
char list_buf[300];
sys_list_c_drive(list_buf, sizeof(list_buf));
lv_obj_t *lbl_list = lv_label_create(scr);
lv_label_set_text(lbl_list, list_buf);
lv_obj_align(lbl_list, LV_ALIGN_TOP_LEFT, 10, 38);
char note_buf[128] = "(empty)";
FILE *f = fopen("/c/note.txt", "r");
if (f) {{
size_t r = fread(note_buf, 1, sizeof(note_buf) - 1, f);
note_buf[r] = '\0';
fclose(f);
}}
files_preview = lv_textarea_create(scr);
lv_obj_set_size(files_preview, 300, 65);
lv_obj_align(files_preview, LV_ALIGN_BOTTOM_MID, 0, -8);
char prev[160];
snprintf(prev, sizeof(prev), "Preview [note.txt]:\n%s", note_buf);
lv_textarea_set_text(files_preview, prev);
lv_screen_load(scr);
}}
static lv_obj_t *ide_code_ta;
static lv_obj_t *ide_out_lbl;
static void ide_run_cb(lv_event_t *e) {{
const char *code = lv_textarea_get_text(ide_code_ta);
char res[128];
sys_run_lua_code(code, false, res, sizeof(res));
lv_label_set_text(ide_out_lbl, res);
}}
static void ide_save_cb(lv_event_t *e) {{
FILE *f = fopen("/c/user_app.mp", "w");
if (f) {{
fprintf(f, "%s", lv_textarea_get_text(ide_code_ta));
fclose(f);
show_notification("Compiled & Saved user_app.mp");
}}
}}
static void open_ide_cb(lv_event_t *e) {{
lv_obj_t *scr = prepare_app_screen("C / VOS IDE 1.1", lv_color_hex(0x1565C0), false);
ide_code_ta = lv_textarea_create(scr);
lv_obj_set_size(ide_code_ta, 310, 82);
lv_obj_align(ide_code_ta, LV_ALIGN_TOP_MID, 0, 35);
lv_textarea_set_text(ide_code_ta, "-- MacroMag IDE 1.1\nreturn 120 + 240");
ide_out_lbl = lv_label_create(scr);
lv_label_set_text(ide_out_lbl, "Ready.");
lv_obj_align(ide_out_lbl, LV_ALIGN_TOP_LEFT, 8, 121);
lv_obj_t *btn_run = lv_button_create(scr);
lv_obj_set_size(btn_run, 55, 24);
lv_obj_align(btn_run, LV_ALIGN_TOP_RIGHT, -68, 119);
lv_obj_set_style_bg_color(btn_run, lv_color_hex(0x2E7D32), 0);
lv_obj_add_event_cb(btn_run, ide_run_cb, LV_EVENT_CLICKED, NULL);
lv_obj_t *lr = lv_label_create(btn_run);
lv_label_set_text(lr, "RUN");
lv_obj_center(lr);
lv_obj_t *btn_sv = lv_button_create(scr);
lv_obj_set_size(btn_sv, 58, 24);
lv_obj_align(btn_sv, LV_ALIGN_TOP_RIGHT, -5, 119);
lv_obj_add_event_cb(btn_sv, ide_save_cb, LV_EVENT_CLICKED, NULL);
lv_obj_t *ls = lv_label_create(btn_sv);
lv_label_set_text(ls, "SAVE");
lv_obj_center(ls);
lv_obj_t *kb = lv_keyboard_create(scr);
lv_obj_set_size(kb, 320, 92);
lv_obj_align(kb, LV_ALIGN_BOTTOM_MID, 0, 0);
lv_keyboard_set_textarea(kb, ide_code_ta);
lv_screen_load(scr);
}}
static lv_obj_t *term_output;
static lv_obj_t *term_input;
static void term_send_cb(lv_event_t *e) {{
const char *cmd = lv_textarea_get_text(term_input);
if (strlen(cmd) == 0) return;
lv_textarea_add_text(term_output, "\n$ ");
lv_textarea_add_text(term_output, cmd);
if (strcmp(cmd, "help") == 0) {{
lv_textarea_add_text(term_output, "\nCmds: help, ls, run <file.mp>, reboot, clear");
}} else if (strcmp(cmd, "ls") == 0) {{
char list_buf[256];
sys_list_c_drive(list_buf, sizeof(list_buf));
lv_textarea_add_text(term_output, "\n");
lv_textarea_add_text(term_output, list_buf);
}} else if (strncmp(cmd, "run ", 4) == 0) {{
char res[128];
sys_run_lua_code(cmd + 4, true, res, sizeof(res));
lv_textarea_add_text(term_output, "\n");
lv_textarea_add_text(term_output, res);
}} else if (strcmp(cmd, "clear") == 0) {{
lv_textarea_set_text(term_output, ">RTOShell 1.1v");
}} else if (strcmp(cmd, "reboot") == 0) {{
esp_restart();
}} else {{
lv_textarea_add_text(term_output, "\nUnknown command. Type 'help'");
}}
lv_textarea_set_text(term_input, "");
}}
static void open_terminal_cb(lv_event_t *e) {{
lv_obj_t *scr = prepare_app_screen("RTOShell 1.1v (C) 2026", lv_color_hex(0x1B1E23), true);
term_output = lv_textarea_create(scr);
lv_obj_set_size(term_output, 310, 85);
lv_obj_align(term_output, LV_ALIGN_TOP_MID, 0, 35);
lv_obj_set_style_bg_color(term_output, lv_color_hex(0x111317), 0);
lv_obj_set_style_text_color(term_output, lv_color_hex(0x4CAF50), 0);
lv_textarea_set_text(term_output, ">RTOShell 1.1v\nTry: 'ls' or 'run hello.mp'");
term_input = lv_textarea_create(scr);
lv_obj_set_size(term_input, 245, 30);
lv_obj_align(term_input, LV_ALIGN_TOP_LEFT, 5, 123);
lv_textarea_set_one_line(term_input, true);
lv_obj_t *btn_run = lv_button_create(scr);
lv_obj_set_size(btn_run, 60, 30);
lv_obj_align(btn_run, LV_ALIGN_TOP_RIGHT, -5, 123);
lv_obj_add_event_cb(btn_run, term_send_cb, LV_EVENT_CLICKED, NULL);
lv_obj_t *lr = lv_label_create(btn_run);
lv_label_set_text(lr, "RUN");
lv_obj_center(lr);
lv_obj_t *kb = lv_keyboard_create(scr);
lv_obj_set_size(kb, 320, 82);
lv_obj_align(kb, LV_ALIGN_BOTTOM_MID, 0, 0);
lv_keyboard_set_textarea(kb, term_input);
lv_screen_load(scr);
}}
static lv_obj_t *calc_display;
static double calc_acc = 0;
static char calc_op = 0;
static bool calc_new_num = true;
static void calc_btn_cb(lv_event_t *e) {{
lv_obj_t *btnm = lv_event_get_target(e);
const char *txt = lv_buttonmatrix_get_button_text(btnm, lv_buttonmatrix_get_selected_button(btnm));
if (!txt) return;
const char cur = lv_label_get_text(calc_display);
if (txt[0] >= '0' && txt[0] <= '9') {{
if (calc_new_num || strcmp(cur, "0") == 0) {{
lv_label_set_text(calc_display, txt);
calc_new_num = false;
}} else {{
char buf[32];
snprintf(buf, sizeof(buf), "%s%s", cur, txt);
lv_label_set_text(calc_display, buf);
}}
}} else if (strcmp(txt, "C") == 0) {{
calc_acc = 0; calc_op = 0; calc_new_num = true;
lv_label_set_text(calc_display, "0");
}} else if (strcmp(txt, "=") == 0) {{
double val = atof(cur);
if (calc_op == '+') calc_acc += val;
else if (calc_op == '-') calc_acc -= val;
else if (calc_op == '') calc_acc *= val;
else if (calc_op == '/' && val != 0) calc_acc /= val;
char buf[32];
snprintf(buf, sizeof(buf), "%.4g", calc_acc);
lv_label_set_text(calc_display, buf);
calc_new_num = true;
}} else {{
calc_acc = atof(cur);
calc_op = txt[0];
calc_new_num = true;
}}
}}
static void open_calc_cb(lv_event_t *e) {{
lv_obj_t *scr = prepare_app_screen("Calculator", lv_color_hex(0x1E88E5), false);
calc_display = lv_label_create(scr);
lv_label_set_text(calc_display, "0");
lv_obj_set_style_text_font(calc_display, &lv_font_montserrat_24, 0);
lv_obj_align(calc_display, LV_ALIGN_TOP_RIGHT, -15, 42);
static const char map[] = {{
"7", "8", "9", "/", "\n",
"4", "5", "6", "", "\n",
"1", "2", "3", "-", "\n",
"C", "0", "=", "+", ""
}};
lv_obj_t *btnm = lv_buttonmatrix_create(scr);
lv_buttonmatrix_set_map(btnm, map);
lv_obj_set_size(btnm, 310, 155);
lv_obj_align(btnm, LV_ALIGN_BOTTOM_MID, 0, -5);
lv_obj_add_event_cb(btnm, calc_btn_cb, LV_EVENT_VALUE_CHANGED, NULL);
lv_screen_load(scr);
}}
static lv_timer_t *stoper_timer = NULL;
static lv_obj_t *stoper_lbl;
static int stoper_sec = 300;
static void stoper_tick(lv_timer_t *t) {{
if (stoper_sec > 0) stoper_sec--;
char buf[16];
snprintf(buf, sizeof(buf), "%02d : %02d", stoper_sec / 60, stoper_sec % 60);
lv_label_set_text(stoper_lbl, buf);
}}
static void stoper_ctrl_cb(lv_event_t *e) {{
int action = (int)(intptr_t)lv_event_get_user_data(e);
if (action == 1 && !stoper_timer) stoper_timer = lv_timer_create(stoper_tick, 1000, NULL);
else if (action == 2 && stoper_timer) {{ lv_timer_delete(stoper_timer); stoper_timer = NULL; }}
else if (action == 3) {{ stoper_sec += 60; stoper_tick(NULL); }}
else if (action == 4 && stoper_sec >= 60) {{ stoper_sec -= 60; stoper_tick(NULL); }}
}}
static void open_stoper_cb(lv_event_t *e) {{
lv_obj_t *scr = prepare_app_screen("Stoper", lv_color_hex(0x212121), true);
stoper_lbl = lv_label_create(scr);
lv_label_set_text(stoper_lbl, "05 : 00");
lv_obj_set_style_text_font(stoper_lbl, &lv_font_montserrat_32, 0);
lv_obj_set_style_text_color(stoper_lbl, lv_color_hex(0xFF5252), 0);
lv_obj_align(stoper_lbl, LV_ALIGN_CENTER, 0, -10);
const char *names[] = {{"START", "PAUSE", "+1m", "-1m"}};
int x_pos[] = {{-110, -35, 40, 110}};
for (int i = 0; i < 4; i++) {{
lv_obj_t b = lv_button_create(scr);
lv_obj_set_size(b, 65, 35);
lv_obj_align(b, LV_ALIGN_BOTTOM_MID, x_pos[i], -20);
lv_obj_add_event_cb(b, stoper_ctrl_cb, LV_EVENT_CLICKED, (void)(intptr_t)(i + 1));
lv_obj_t *l = lv_label_create(b);
lv_label_set_text(l, names[i]);
lv_obj_center(l);
}}
lv_screen_load(scr);
}}
static void create_ap_cb(lv_event_t *e) {{
sys_wifi_start_ap("MacroMag_S3_AP", "12345678");
show_notification("AP Active: MacroMag_S3_AP");
}}
static void sec_mode_cb(lv_event_t *e) {{
int mode = (int)(intptr_t)lv_event_get_user_data(e);
sys_save_security(mode, "2026");
const char *names[] = {{"None", "PIN (2026)", "Password (2026)", "Swipe"}};
char msg[64];
snprintf(msg, sizeof(msg), "Lock Mode: %s", names[mode]);
show_notification(msg);
}}
static void toggle_dnd_cb(lv_event_t *e) {{
dnd_enabled = !dnd_enabled;
lv_obj_t *lbl = lv_obj_get_child(lv_event_get_target(e), 0);
lv_label_set_text(lbl, dnd_enabled ? "Activity: Do Not Disturb" : "Activity: Normal");
}}
static void slider_screen_cb(lv_event_t *e) {{
screen_brightness = (int)lv_slider_get_value(lv_event_get_target(e));
}}
static void slider_sound_cb(lv_event_t *e) {{
system_volume = (int)lv_slider_get_value(lv_event_get_target(e));
}}
static void open_settings_cb(lv_event_t *e) {{
lv_obj_t *scr = prepare_app_screen("SETTINGS - MacroMag OS", lv_color_hex(0x37474F), true);
lv_obj_t *tabview = lv_tabview_create(scr);
lv_obj_set_size(tabview, 320, 208);
lv_obj_align(tabview, LV_ALIGN_BOTTOM_MID, 0, 0);
lv_obj_t *t_net = lv_tabview_add_tab(tabview, "Net");
lv_obj_t *t_sec = lv_tabview_add_tab(tabview, "Sec");
lv_obj_t *t_hw  = lv_tabview_add_tab(tabview, "Scr/Snd");
lv_obj_t *t_sys = lv_tabview_add_tab(tabview, "Info/OTA");
lv_obj_t *l_wifi = lv_label_create(t_net);
lv_label_set_text(l_wifi, "Wi-Fi: NETIASPOT (Connected)\nBluetooth: ON");
lv_obj_align(l_wifi, LV_ALIGN_TOP_LEFT, 5, 5);
lv_obj_t *btn_ap = lv_button_create(t_net);
lv_obj_set_size(btn_ap, 220, 38);
lv_obj_align(btn_ap, LV_ALIGN_BOTTOM_MID, 0, -15);
lv_obj_set_style_bg_color(btn_ap, lv_color_hex(0x43A047), 0);
lv_obj_add_event_cb(btn_ap, create_ap_cb, LV_EVENT_CLICKED, NULL);
lv_obj_t *lap = lv_label_create(btn_ap);
lv_label_set_text(lap, "+ Create Own Wi-Fi");
lv_obj_center(lap);
const char *sec_opts[] = {{"None", "PIN (2026)", "Pass", "Swipe"}};
for (int i = 0; i < 4; i++) {{
lv_obj_t b = lv_button_create(t_sec);
lv_obj_set_size(b, 135, 34);
lv_obj_set_pos(b, (i % 2) * 145 + 5, (i / 2) * 44 + 10);
lv_obj_add_event_cb(b, sec_mode_cb, LV_EVENT_CLICKED, (void)(intptr_t)i);
lv_obj_t *l = lv_label_create(b);
lv_label_set_text(l, sec_opts[i]);
lv_obj_center(l);
}}
lv_obj_t *ls = lv_label_create(t_hw);
lv_label_set_text(ls, "Screen Light (1-5):");
lv_obj_set_pos(ls, 5, 5);
lv_obj_t *sl_scr = lv_slider_create(t_hw);
lv_slider_set_range(sl_scr, 1, 5);
lv_slider_set_value(sl_scr, screen_brightness, LV_ANIM_OFF);
lv_obj_set_size(sl_scr, 130, 12);
lv_obj_set_pos(sl_scr, 155, 8);
lv_obj_add_event_cb(sl_scr, slider_screen_cb, LV_EVENT_VALUE_CHANGED, NULL);
lv_obj_t *lv = lv_label_create(t_hw);
lv_label_set_text(lv, "Sound Vol (1-5):");
lv_obj_set_pos(lv, 5, 38);
lv_obj_t *sl_snd = lv_slider_create(t_hw);
lv_slider_set_range(sl_snd, 1, 5);
lv_slider_set_value(sl_snd, system_volume, LV_ANIM_OFF);
lv_obj_set_size(sl_snd, 130, 12);
lv_obj_set_pos(sl_snd, 155, 41);
lv_obj_add_event_cb(sl_snd, slider_sound_cb, LV_EVENT_VALUE_CHANGED, NULL);
lv_obj_t *btn_dnd = lv_button_create(t_hw);
lv_obj_set_size(btn_dnd, 260, 34);
lv_obj_align(btn_dnd, LV_ALIGN_BOTTOM_MID, 0, -10);
lv_obj_add_event_cb(btn_dnd, toggle_dnd_cb, LV_EVENT_CLICKED, NULL);
lv_obj_t *ldnd = lv_label_create(btn_dnd);
lv_label_set_text(ldnd, dnd_enabled ? "Activity: Do Not Disturb" : "Activity: Normal");
lv_obj_center(ldnd);
lv_obj_t *l_info = lv_label_create(t_sys);
lv_label_set_text(l_info,
"System: MacroMag OS 3.01 (Official)\n"
"Kernel: 3.01 | Security: 1 Jan 2027\n"
"Date: 25 DEC 2026 (Auto Wi-Fi)\n"
"OTA: Your System Is Up To Date.");
lv_obj_align(l_info, LV_ALIGN_TOP_LEFT, 5, 5);
lv_screen_load(scr);
}}
static void install_app_cb(lv_event_t *e) {{
const char pkg_file = (const char)lv_event_get_user_data(e);
char url[128];
snprintf(url, sizeof(url), "{REPO_BASE_URL}", pkg_file);
if (!sys_download_mp_app(url, pkg_file)) {{
char path[64];
snprintf(path, sizeof(path), "/c/%s", pkg_file);
FILE *f = fopen(path, "w");
if (f) {{
fprintf(f, "return 'Started %s (Installed Package)'\n", pkg_file);
fclose(f);
}}
show_notification("Installed .mp package to C:/");
}} else {{
show_notification("Downloaded from server!");
}}
go_desktop_cb(NULL);
}}
static void open_store_cb(lv_event_t *e) {{
lv_obj_t *scr = prepare_app_screen("App Store - Recommended", lv_color_hex(0x8E24AA), false);
const char *names[] = {{"Taxi Racing 2", "Chess Master", "Calendar"}};
const char *files[] = {{"taxi.mp", "chess.mp", "calendar.mp"}};
for (int i = 0; i < 3; i++) {{
lv_obj_t *row = lv_obj_create(scr);
lv_obj_set_size(row, 300, 48);
lv_obj_align(row, LV_ALIGN_TOP_MID, 0, 40 + i * 54);
lv_obj_clear_flag(row, LV_OBJ_FLAG_SCROLLABLE);
lv_obj_t *lbl = lv_label_create(row);
lv_label_set_text(lbl, names[i]);
lv_obj_align(lbl, LV_ALIGN_LEFT_MID, 5, 0);
lv_obj_t btn = lv_button_create(row);
lv_obj_set_size(btn, 95, 30);
lv_obj_align(btn, LV_ALIGN_RIGHT_MID, 0, 0);
lv_obj_set_style_bg_color(btn, lv_color_hex(0x43A047), 0);
lv_obj_add_event_cb(btn, install_app_cb, LV_EVENT_CLICKED, (void)files[i]);
lv_obj_t *bl = lv_label_create(btn);
lv_label_set_text(bl, "Download");
lv_obj_center(bl);
}}
lv_screen_load(scr);
}}
static void unlock_success(void) {{
entered_secret[0] = '\0';
lv_screen_load_anim(scr_desktop, LV_SCR_LOAD_ANIM_MOVE_TOP, 250, 0, false);
show_notification("Connected To Wifi (NETIASPOT)");
}}
static void swipe_unlock_cb(lv_event_t *e) {{
unlock_success();
}}
static void pin_pad_cb(lv_event_t *e) {{
lv_obj_t *btnm = lv_event_get_target(e);
const char *txt = lv_buttonmatrix_get_button_text(btnm, lv_buttonmatrix_get_selected_button(btnm));
if (!txt) return;
if (strcmp(txt, "C") == 0) {{
entered_secret[0] = '\0';
lv_label_set_text(pin_dots_lbl, "Enter PIN: ____");
}} else if (strcmp(txt, "OK") == 0) {{
if (strcmp(entered_secret, saved_secret) == 0) {{
unlock_success();
}} else {{
entered_secret[0] = '\0';
lv_label_set_text(pin_dots_lbl, "Wrong PIN! Try 2026");
}}
}} else if (strlen(entered_secret) < 12) {{
strcat(entered_secret, txt);
char mask[32];
snprintf(mask, sizeof(mask), "PIN: %s", entered_secret);
lv_label_set_text(pin_dots_lbl, mask);
}}
}}
static void build_macromag_ui(void) {{
int sec_mode = sys_load_security(saved_secret, sizeof(saved_secret));
scr_lock = lv_obj_create(NULL);
lv_obj_set_style_bg_color(scr_lock, lv_color_hex(0x3B2667), 0);
lv_obj_set_style_bg_grad_color(scr_lock, lv_color_hex(0xBC78EC), 0);
lv_obj_set_style_bg_grad_dir(scr_lock, LV_GRAD_DIR_VER, 0);
if (sec_mode == 1 || sec_mode == 2) {{
pin_dots_lbl = lv_label_create(scr_lock);
lv_label_set_text(pin_dots_lbl, "Enter PIN (Default: 2026)");
lv_obj_set_style_text_color(pin_dots_lbl, lv_color_white(), 0);
lv_obj_align(pin_dots_lbl, LV_ALIGN_TOP_MID, 0, 12);
static const char *pin_map[] = {{
"1", "2", "3", "\n",
"4", "5", "6", "\n",
"7", "8", "9", "\n",
"C", "0", "OK", ""
}};
lv_obj_t *pad = lv_buttonmatrix_create(scr_lock);
lv_buttonmatrix_set_map(pad, pin_map);
lv_obj_set_size(pad, 240, 185);
lv_obj_align(pad, LV_ALIGN_BOTTOM_MID, 0, -10);
lv_obj_add_event_cb(pad, pin_pad_cb, LV_EVENT_VALUE_CHANGED, NULL);
}} else {{
lv_obj_t *logo_m = lv_label_create(scr_lock);
lv_label_set_text(logo_m, "MM");
lv_obj_set_style_text_font(logo_m, &lv_font_montserrat_24, 0);
lv_obj_set_style_text_color(logo_m, lv_color_white(), 0);
lv_obj_align(logo_m, LV_ALIGN_TOP_MID, 0, 12);
lv_obj_t *clock_lbl = lv_label_create(scr_lock);
lv_label_set_text(clock_lbl, "09:04");
lv_obj_set_style_text_font(clock_lbl, &lv_font_montserrat_32, 0);
lv_obj_set_style_text_color(clock_lbl, lv_color_white(), 0);
lv_obj_align(clock_lbl, LV_ALIGN_CENTER, 0, -20);
lv_obj_t *date_lbl = lv_label_create(scr_lock);
lv_label_set_text(date_lbl, "Fri. 25 December 2026");
lv_obj_set_style_text_color(date_lbl, lv_color_white(), 0);
lv_obj_align(date_lbl, LV_ALIGN_CENTER, 0, 15);
lv_obj_t *btn_unlock = lv_button_create(scr_lock);
lv_obj_set_size(btn_unlock, 180, 38);
lv_obj_align(btn_unlock, LV_ALIGN_BOTTOM_MID, 0, -18);
lv_obj_set_style_bg_opa(btn_unlock, LV_OPA_30, 0);
lv_obj_add_event_cb(btn_unlock, swipe_unlock_cb, LV_EVENT_CLICKED, NULL);
lv_obj_t *lu = lv_label_create(btn_unlock);
lv_label_set_text(lu, "Swipe To Unlock");
lv_obj_center(lu);
}}
scr_desktop = lv_obj_create(NULL);
lv_obj_set_style_bg_color(scr_desktop, lv_color_hex(0x4A148C), 0);
lv_obj_set_style_bg_grad_color(scr_desktop, lv_color_hex(0x7B1FA2), 0);
lv_obj_set_style_bg_grad_dir(scr_desktop, LV_GRAD_DIR_HOR, 0);
lv_obj_t *top_bar = lv_obj_create(scr_desktop);
lv_obj_set_size(top_bar, 320, 26);
lv_obj_align(top_bar, LV_ALIGN_TOP_MID, 0, 0);
lv_obj_set_style_bg_color(top_bar, lv_color_hex(0x121212), 0);
lv_obj_set_style_border_width(top_bar, 0, 0);
lv_obj_set_style_radius(top_bar, 0, 0);
lv_obj_clear_flag(top_bar, LV_OBJ_FLAG_SCROLLABLE);
lv_obj_t *tb_l = lv_label_create(top_bar);
lv_label_set_text(tb_l, "09:08  WiFi");
lv_obj_set_style_text_color(tb_l, lv_color_white(), 0);
lv_obj_align(tb_l, LV_ALIGN_LEFT_MID, 4, 0);
lv_obj_t *tb_c = lv_label_create(top_bar);
lv_label_set_text(tb_c, "MacroMag OS");
lv_obj_set_style_text_color(tb_c, lv_color_white(), 0);
lv_obj_align(tb_c, LV_ALIGN_CENTER, 0, 0);
lv_obj_t *tb_r = lv_label_create(top_bar);
lv_label_set_text(tb_r, "100%");
lv_obj_set_style_text_color(tb_r, lv_color_hex(0x76FF03), 0);
lv_obj_align(tb_r, LV_ALIGN_RIGHT_MID, -4, 0);
const char *icons[] = {{"Settings", "Editor", "Store", "Files", "Terminal", "C IDE", "Calc", "Stoper"}};
lv_color_t colors[] = {{
lv_color_hex(0x78909C), lv_color_hex(0xFFA726), lv_color_hex(0xEC407A), lv_color_hex(0xFFCA28),
lv_color_hex(0x424242), lv_color_hex(0x1E88E5), lv_color_hex(0x5C6BC0), lv_color_hex(0xEF5350)
}};
lv_event_cb_t callbacks[] = {{
open_settings_cb, open_editor_cb, open_store_cb, open_files_cb,
open_terminal_cb, open_ide_cb,    open_calc_cb,  open_stoper_cb
}};
for (int i = 0; i < 8; i++) {{
int col = i % 4, row = i / 4;
lv_obj_t *btn = lv_button_create(scr_desktop);
lv_obj_set_size(btn, 64, 52);
lv_obj_set_pos(btn, 14 + col * 76, 36 + row * 78);
lv_obj_set_style_bg_color(btn, colors[i], 0);
lv_obj_add_event_cb(btn, callbacks[i], LV_EVENT_CLICKED, NULL);
lv_obj_t *lbl = lv_label_create(scr_desktop);
lv_label_set_text(lbl, icons[i]);
lv_obj_set_style_text_color(lbl, lv_color_white(), 0);
lv_obj_set_pos(lbl, 16 + col * 76, 91 + row * 78);
}}
lv_obj_t *btn_bios = lv_button_create(scr_desktop);
lv_obj_set_size(btn_bios, 60, 26);
lv_obj_align(btn_bios, LV_ALIGN_BOTTOM_LEFT, 8, -6);
lv_obj_set_style_bg_color(btn_bios, lv_color_white(), 0);
lv_obj_add_event_cb(btn_bios, open_bios_cb, LV_EVENT_CLICKED, NULL);
lv_obj_t *lb = lv_label_create(btn_bios);
lv_label_set_text(lb, "BIOS");
lv_obj_set_style_text_color(lb, lv_color_black(), 0);
lv_obj_center(lb);
notif_banner = lv_obj_create(lv_layer_top());
lv_obj_set_size(notif_banner, 240, 48);
lv_obj_align(notif_banner, LV_ALIGN_TOP_RIGHT, -6, 30);
lv_obj_set_style_bg_color(notif_banner, lv_color_white(), 0);
lv_obj_add_flag(notif_banner, LV_OBJ_FLAG_HIDDEN);
lv_obj_clear_flag(notif_banner, LV_OBJ_FLAG_SCROLLABLE);
notif_label = lv_label_create(notif_banner);
lv_obj_set_style_text_color(notif_label, lv_color_black(), 0);
lv_obj_align(notif_label, LV_ALIGN_LEFT_MID, 2, 0);
lv_obj_t *btn_hide = lv_button_create(notif_banner);
lv_obj_set_size(btn_hide, 45, 24);
lv_obj_align(btn_hide, LV_ALIGN_BOTTOM_RIGHT, 2, 4);
lv_obj_set_style_bg_color(btn_hide, lv_color_hex(0x333333), 0);
lv_obj_add_event_cb(btn_hide, hide_notif_cb, LV_EVENT_CLICKED, NULL);
lv_obj_t *lh = lv_label_create(btn_hide);
lv_label_set_text(lh, "Hide");
lv_obj_center(lh);
scr_app = lv_obj_create(NULL);
if (sec_mode == 0) {{
lv_screen_load(scr_desktop);
}} else {{
lv_screen_load(scr_lock);
}}
}}
static void lv_tick_task(void *arg) {{
lv_tick_inc(5);
}}
static void gui_task(void *pvParameter) {{
init_usb_virtual_screen();
build_macromag_ui();
const esp_timer_create_args_t tick_args = {{ .callback = &lv_tick_task, .name = "lv_tick" }};
esp_timer_handle_t tick_timer;
esp_timer_create(&tick_args, &tick_timer);
esp_timer_start_periodic(tick_timer, 5000);
while (1) {{
lv_timer_handler();
vTaskDelay(pdMS_TO_TICKS(10));
}}
}}
void app_main(void) {{
esp_err_t ret = nvs_flash_init();
if (ret == ESP_ERR_NVS_NO_FREE_PAGES || ret == ESP_ERR_NVS_NEW_VERSION_FOUND) {{
nvs_flash_erase();
nvs_flash_init();
}}
sys_init_storage();
sys_init_wifi();
xTaskCreatePinnedToCore(gui_task, "MacroMag_GUI", 20480, NULL, 5, NULL, 1);
}}
"""
def run_bash(cmd, cwd=None):
subprocess.run(["bash", "-c", cmd], cwd=cwd, check=True)
def main():
print("=== [1/5] Instalacja narzedzi i klonowanie ESP-IDF ===")
run_bash("sudo apt-get update -qq && sudo apt-get install -y -qq git wget flex bison gperf python3 python3-pip python3-venv cmake ninja-build ccache libffi-dev libssl-dev dfu-util libusb-1.0-0")
os.makedirs(os.path.dirname(IDF_DIR), exist_ok=True)
if not os.path.exists(IDF_DIR):
run_bash(f"git clone -b v5.3.1 --recursive {ESP_IDF_URL} {IDF_DIR}")
run_bash(f"{IDF_DIR}/install.sh esp32s3")
print("=== [2/5] Tworzenie projektu pod ESP32-S3-DevKitC-1 N16R8 ===")
if os.path.exists(WORK_DIR):
shutil.rmtree(WORK_DIR)
export_cmd = f"source {IDF_DIR}/export.sh && "
run_bash(export_cmd + f"idf.py create-project -p {WORK_DIR} macromag_os")
run_bash(export_cmd + "idf.py set-target esp32s3", cwd=WORK_DIR)
run_bash(export_cmd + 'idf.py add-dependency "lvgl/lvgl^9.2.0" && idf.py add-dependency "georgik/lua^5.4.6"', cwd=WORK_DIR)
default_c = os.path.join(WORK_DIR, "main", "macromag_os.c")
if os.path.exists(default_c):
os.remove(default_c)
with open(os.path.join(WORK_DIR, "main", "CMakeLists.txt"), "w") as f:
f.write('idf_component_register(SRCS "mm.c" INCLUDE_DIRS ".")\n')
with open(os.path.join(WORK_DIR, "partitions.csv"), "w") as f:
f.write("""# Name,   Type, SubType, Offset,  Size, Flags
nvs,      data, nvs,     0x9000,  0x6000,
otadata,  data, ota,     0xf000,  0x2000,
phy_init, data, phy,     0x11000, 0x1000,
ota_0,    app,  ota_0,   0x20000, 3M,
ota_1,    app,  ota_1,   0x320000,3M,
storage,  data, spiffs,  0x620000,8M,
""")
with open(os.path.join(WORK_DIR, "sdkconfig.defaults"), "w") as f:
f.write("""CONFIG_IDF_TARGET="esp32s3"
CONFIG_PARTITION_TABLE_CUSTOM=y
CONFIG_PARTITION_TABLE_CUSTOM_FILENAME="partitions.csv"
CONFIG_ESPTOOLPY_FLASHSIZE_16MB=y
CONFIG_ESPTOOLPY_FLASHMODE_DIO=y
CONFIG_ESPTOOLPY_FLASHFREQ_80M=y
CONFIG_SPIRAM=y
CONFIG_SPIRAM_MODE_OCT=y
CONFIG_SPIRAM_SPEED_80M=y
CONFIG_ESP_CONSOLE_NONE=y
CONFIG_LV_COLOR_DEPTH_16=y
CONFIG_LV_FONT_MONTSERRAT_14=y
CONFIG_LV_FONT_MONTSERRAT_24=y
CONFIG_LV_FONT_MONTSERRAT_32=y
""")
print("=== [3/5] Zapisywanie kodu monolitu main/mm.c ===")
with open(os.path.join(WORK_DIR, "main", "mm.c"), "w") as f:
f.write(MM_C_CODE)
print("=== [4/5] Kompilacja firmware'u ===")
run_bash(export_cmd + "idf.py build", cwd=WORK_DIR)
print("=== [5/5] Scalanie binarki i generowanie manifest.json ===")
merge_cmd = (
f"esptool.py --chip esp32s3 merge_bin -o {OUT_BIN} "
"--flash_mode dio --flash_freq 80m --flash_size 16MB "
"0x0 build/bootloader/bootloader.bin "
"0x8000 build/partition_table/partition-table.bin "
"0x10000 build/macromag_os.bin"
)
run_bash(export_cmd + merge_cmd, cwd=WORK_DIR)
with open(OUT_MANIFEST, "w") as f:
f.write("""{
"name": "MacroMag OS for ESP32-S3",
"version": "3.01",
"new_install_prompt_erase": true,
"builds": [
{
"chipFamily": "ESP32-S3",
"parts": [
{ "path": "MacroMagOS_v3.01_ESP32S3.bin", "offset": 0 }
]
}
]
}
""")
print("==========================================================")
print(f"GOTOWE! Plik binarny: {OUT_BIN}")
print(f"Manifest WWW: {OUT_MANIFEST}")
print("==========================================================")
if name == "main":
main()


