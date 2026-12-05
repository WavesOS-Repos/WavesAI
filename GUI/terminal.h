// ---------------------------------------------------------------------------
// terminal.h — a real terminal embedded in the Emberflux (raylib) window.
//
//   1. PTY + forked shell (zsh, else $SHELL, else bash) — a genuine shell.
//   2. libvterm parses the shell's output (colors, cursor moves, etc.).
//   3. Drawn with raylib (DrawRectangle / DrawTextCodepoint) using a TTF
//      loaded by raylib itself — no GLEW, no second GL loader, no
//      stb_truetype needed.
//
// Input: call handle_input() once per frame while the terminal is focused.
// It reads raylib's keyboard state (GetCharPressed / IsKeyPressed).
// ---------------------------------------------------------------------------
#pragma once

#include "raylib.h"
#include <vterm.h>

#include <algorithm>
#include <cerrno>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fcntl.h>
#include <pty.h>
#include <signal.h>
#include <string>
#include <sys/ioctl.h>
#include <sys/wait.h>
#include <termios.h>
#include <unistd.h>
#include <vector>

// ---------------------------------------------------------------------------
struct TermPTY {
    int   master_fd = -1;
    pid_t child_pid = -1;

    bool spawn(int rows, int cols) {
        struct winsize ws{};
        ws.ws_row = (unsigned short)rows;
        ws.ws_col = (unsigned short)cols;

        pid_t pid = forkpty(&master_fd, nullptr, nullptr, &ws);
        if (pid < 0) {
            fprintf(stderr, "terminal: forkpty failed: %s\n", strerror(errno));
            return false;
        }
        if (pid == 0) {
            setenv("TERM", "xterm-256color", 1);
            const char* shell = "/bin/zsh";
            if (access(shell, X_OK) != 0) {
                const char* env_shell = getenv("SHELL");
                shell = (env_shell && access(env_shell, X_OK) == 0) ? env_shell : "/bin/bash";
            }
            execl(shell, shell, "-l", (char*)nullptr);
            _exit(127);
        }
        child_pid = pid;
        int flags = fcntl(master_fd, F_GETFL, 0);
        fcntl(master_fd, F_SETFL, flags | O_NONBLOCK);
        return true;
    }

    void resize(int rows, int cols) {
        if (master_fd < 0) return;
        struct winsize ws{};
        ws.ws_row = (unsigned short)rows;
        ws.ws_col = (unsigned short)cols;
        ioctl(master_fd, TIOCSWINSZ, &ws);
    }

    int read_nonblock(char* buf, size_t buflen) {
        if (master_fd < 0) return -1;
        ssize_t n = read(master_fd, buf, buflen);
        if (n > 0) return (int)n;
        if (n == 0) return -1;
        if (errno == EAGAIN || errno == EWOULDBLOCK) return 0;
        return -1;
    }

    void write_all(const char* data, size_t len) {
        if (master_fd < 0) return;
        size_t off = 0;
        while (off < len) {
            ssize_t n = write(master_fd, data + off, len - off);
            if (n <= 0) break;
            off += (size_t)n;
        }
    }

    bool child_alive() {
        if (child_pid <= 0) return false;
        int status;
        pid_t r = waitpid(child_pid, &status, WNOHANG);
        if (r == 0) return true;
        child_pid = -1;
        return false;
    }

    void shutdown() {
        if (child_pid > 0) {
            kill(child_pid, SIGHUP);
            int status;
            waitpid(child_pid, &status, 0);
            child_pid = -1;
        }
        if (master_fd >= 0) { close(master_fd); master_fd = -1; }
    }
};

// ---------------------------------------------------------------------------
class EmbeddedTerminal {
public:
    // Call after InitWindow(). panel_w/h are the initial panel size in px.
    bool init(const char* font_path, int panel_w, int panel_h, float font_px = 15.0f) {
        font_px_ = font_px;

        // ASCII + Latin-1/Latin-Ext + box drawing + block elements + a few
        // arrows/bullets: enough for prompts, htop, ls --tree, etc.
        std::vector<int> cps;
        for (int c = 32; c <= 126; c++) cps.push_back(c);
        for (int c = 0xA0; c <= 0x17F; c++) cps.push_back(c);
        for (int c = 0x2190; c <= 0x2193; c++) cps.push_back(c);
        cps.push_back(0x2022);
        for (int c = 0x2500; c <= 0x259F; c++) cps.push_back(c);
        font_ = LoadFontEx(font_path, (int)font_px, cps.data(), (int)cps.size());
        if (font_.texture.id == 0 || font_.glyphCount == 0) {
            fprintf(stderr, "terminal: could not load font '%s'\n", font_path);
            return false;
        }
        SetTextureFilter(font_.texture, TEXTURE_FILTER_BILINEAR);
        font_loaded_ = true;

        // codepoint -> glyph index table (raylib's GetGlyphIndex is a linear scan).
        cp_index_.assign(0x2600, -1);
        for (int i = 0; i < font_.glyphCount; i++) {
            int v = font_.glyphs[i].value;
            if (v >= 0 && v < (int)cp_index_.size()) cp_index_[v] = i;
        }

        cell_w_ = std::max(1.0f, std::floor(MeasureTextEx(font_, "M", font_px_, 0).x + 0.5f));
        cell_h_ = std::ceil(font_px_ * 1.25f);
        grid_for(panel_w, panel_h, rows_, cols_);

        return start_shell();
    }

    bool ok() const { return ok_; }
    bool child_alive() { return pty_.child_alive(); }

    // Kill the dead shell (if any) and start a fresh one in the same panel.
    bool restart_shell() { stop_shell(); return start_shell(); }

    void set_panel(float x, float y, float w, float h) {
        if (x != px_ || y != py_ || w != pw_ || h != ph_) dirty_ = true;
        px_ = x; py_ = y; pw_ = w; ph_ = h;
    }
    bool contains(float mx, float my) const {
        return mx >= px_ && mx <= px_ + pw_ && my >= py_ && my <= py_ + ph_;
    }
    void set_accent(Color c) { accent_ = c; }
    void set_focused(bool f) { focused_ = f; }
    bool focused() const { return focused_; }

    void pump_pty() {
        if (!ok_) return;
        char buf[4096];
        for (int i = 0; i < 8; i++) {          // cap per frame so `yes` can't starve rendering
            int n = pty_.read_nonblock(buf, sizeof(buf));
            if (n > 0) { vterm_input_write(vt_, buf, (size_t)n); dirty_ = true; }
            else break;
        }
    }

    // Re-flow the character grid when the panel is resized.
    void resize_panel(int panel_w, int panel_h) {
        if (!ok_) return;
        int r, c;
        grid_for(panel_w, panel_h, r, c);
        if (r == rows_ && c == cols_) return;
        rows_ = r; cols_ = c; dirty_ = true;
        vterm_set_size(vt_, rows_, cols_);
        pty_.resize(rows_, cols_);
    }

    // Esc is NOT consumed here — main() uses it to unfocus the terminal.
    void handle_input() {
        if (!ok_) return;
        const bool ctrl  = IsKeyDown(KEY_LEFT_CONTROL) || IsKeyDown(KEY_RIGHT_CONTROL);
        const bool shift = IsKeyDown(KEY_LEFT_SHIFT)   || IsKeyDown(KEY_RIGHT_SHIFT);
        const bool alt   = IsKeyDown(KEY_LEFT_ALT)     || IsKeyDown(KEY_RIGHT_ALT);

        VTermModifier vmod = VTERM_MOD_NONE;
        if (shift) vmod = (VTermModifier)(vmod | VTERM_MOD_SHIFT);
        if (ctrl)  vmod = (VTermModifier)(vmod | VTERM_MOD_CTRL);
        if (alt)   vmod = (VTermModifier)(vmod | VTERM_MOD_ALT);

        // Printable characters (already shift/layout-resolved by the OS).
        int cp;
        while ((cp = GetCharPressed()) > 0)
            vterm_keyboard_unichar(vt_, (uint32_t)cp, alt ? VTERM_MOD_ALT : VTERM_MOD_NONE);

        auto hit = [](int k) { return IsKeyPressed(k) || IsKeyPressedRepeat(k); };

        struct KeyMap { int rl; VTermKey vk; };
        static const KeyMap map[] = {
            { KEY_ENTER,     VTERM_KEY_ENTER    }, { KEY_KP_ENTER, VTERM_KEY_KP_ENTER },
            { KEY_TAB,       VTERM_KEY_TAB      }, { KEY_BACKSPACE, VTERM_KEY_BACKSPACE },
            { KEY_UP,        VTERM_KEY_UP       }, { KEY_DOWN,  VTERM_KEY_DOWN  },
            { KEY_LEFT,      VTERM_KEY_LEFT     }, { KEY_RIGHT, VTERM_KEY_RIGHT },
            { KEY_HOME,      VTERM_KEY_HOME     }, { KEY_END,   VTERM_KEY_END   },
            { KEY_PAGE_UP,   VTERM_KEY_PAGEUP   }, { KEY_PAGE_DOWN, VTERM_KEY_PAGEDOWN },
            { KEY_DELETE,    VTERM_KEY_DEL      }, { KEY_INSERT, VTERM_KEY_INS  },
        };
        for (const auto& m : map)
            if (hit(m.rl)) vterm_keyboard_key(vt_, m.vk, vmod);

        for (int i = 0; i < 12; i++)
            if (hit(KEY_F1 + i)) vterm_keyboard_key(vt_, (VTermKey)VTERM_KEY_FUNCTION(i + 1), vmod);

        // Ctrl+Shift+V = paste (plain Ctrl+V must reach the shell as ^V).
        if (ctrl && shift && hit(KEY_V)) {
            const char* clip = GetClipboardText();
            if (clip && *clip) {
                vterm_keyboard_start_paste(vt_);
                pty_.write_all(clip, std::strlen(clip));
                vterm_keyboard_end_paste(vt_);
            }
            return;
        }

        // Ctrl+<letter> -> control byte (GLFW never sends these as chars).
        if (ctrl && !shift) {
            for (int i = 0; i < 26; i++) {
                if (hit(KEY_A + i)) {
                    char c = (char)(1 + i);
                    if (alt) pty_.write_all("\x1b", 1);
                    pty_.write_all(&c, 1);
                }
            }
            if (hit(KEY_SPACE)) { char z = 0; pty_.write_all(&z, 1); }
            if (hit(KEY_LEFT_BRACKET))  { char c = 0x1b; pty_.write_all(&c, 1); }
            if (hit(KEY_BACKSLASH))     { char c = 0x1c; pty_.write_all(&c, 1); }
            if (hit(KEY_RIGHT_BRACKET)) { char c = 0x1d; pty_.write_all(&c, 1); }
        }
    }

    void render() {
        if (!ok_) return;
        // The panel fill / glowing border are drawn by the caller (see drawGlowPanel in main.cpp).
        BeginScissorMode((int)px_, (int)py_, (int)pw_, (int)ph_);

        // The character grid is only re-read from libvterm when something changed
        // (new PTY output, resize, panel moved). Otherwise we replay the cached list.
        if (dirty_) { rebuild_cache(); dirty_ = false; }
        for (const auto& b : bgs_) DrawRectangleRec(b.r, b.c);
        for (const auto& g : glyphs_) DrawTexturePro(font_.texture, g.src, g.dst, Vector2{0, 0}, 0.0f, g.col);

        // Cursor (drawn separately so it also shows on blank cells).
        VTermPos cp;
        vterm_state_get_cursorpos(vterm_obtain_state(vt_), &cp);
        if (cp.row >= 0 && cp.row < rows_ && cp.col >= 0 && cp.col < cols_) {
            float cx = px_ + 4 + cp.col * cell_w_;
            float cy = py_ + 4 + cp.row * cell_h_;
            if (focused_) {
                DrawRectangleRec(Rectangle{cx, cy, cell_w_, cell_h_}, Color{accent_.r, accent_.g, accent_.b, 225});
                VTermScreenCell cell;
                if (vterm_screen_get_cell(screen_, cp, &cell) && cell.chars[0] > ' ') {
                    GlyphDraw g;
                    if (make_glyph(cell.chars[0], cx, cy + (cell_h_ - font_px_) * 0.5f, BLACK, g))
                        DrawTexturePro(font_.texture, g.src, g.dst, Vector2{0, 0}, 0.0f, g.col);
                }
            } else {
                DrawRectangleLinesEx(Rectangle{cx, cy, cell_w_, cell_h_}, 1.0f, Color{accent_.r, accent_.g, accent_.b, 150});
            }
        }

        EndScissorMode();
    }

    void destroy() {
        stop_shell();
        if (font_loaded_) { UnloadFont(font_); font_loaded_ = false; }
    }

    int   rows()   const { return rows_; }
    int   cols()   const { return cols_; }
    float cell_w() const { return cell_w_; }
    float cell_h() const { return cell_h_; }

private:
    struct BgDraw    { Rectangle r; Color c; };
    struct GlyphDraw { Rectangle src, dst; Color col; };

    // Same math as raylib's DrawTextCodepoint, but with a direct index lookup.
    bool make_glyph(uint32_t cp, float x, float y, Color col, GlyphDraw& out) const {
        int idx = (cp < cp_index_.size()) ? cp_index_[cp] : -1;
        if (idx < 0) idx = cp_index_['?'];
        if (idx < 0) return false;
        const float s = font_px_ / (float)font_.baseSize;
        const float pad = (float)font_.glyphPadding;
        const Rectangle& rc = font_.recs[idx];
        out.dst = Rectangle{ x + font_.glyphs[idx].offsetX * s - pad * s,
                             y + font_.glyphs[idx].offsetY * s - pad * s,
                             (rc.width + 2.0f * pad) * s, (rc.height + 2.0f * pad) * s };
        out.src = Rectangle{ rc.x - pad, rc.y - pad, rc.width + 2.0f * pad, rc.height + 2.0f * pad };
        out.col = col;
        return true;
    }

    void rebuild_cache() {
        bgs_.clear(); glyphs_.clear();
        for (int row = 0; row < rows_; row++) {
            for (int col = 0; col < cols_; col++) {
                VTermScreenCell cell;
                if (!vterm_screen_get_cell(screen_, VTermPos{row, col}, &cell)) continue;

                VTermColor fg = cell.fg, bg = cell.bg;
                vterm_screen_convert_color_to_rgb(screen_, &fg);
                vterm_screen_convert_color_to_rgb(screen_, &bg);
                bool has_bg = !VTERM_COLOR_IS_DEFAULT_BG(&cell.bg);
                if (cell.attrs.reverse) { std::swap(fg, bg); has_bg = true; }

                float cx = px_ + 4 + col * cell_w_;
                float cy = py_ + 4 + row * cell_h_;
                if (has_bg)
                    bgs_.push_back({ Rectangle{cx, cy, cell_w_, cell_h_},
                                     Color{bg.rgb.red, bg.rgb.green, bg.rgb.blue, 255} });

                uint32_t ch = cell.chars[0];
                if (ch > ' ') {
                    GlyphDraw g;
                    if (make_glyph(ch, cx, cy + (cell_h_ - font_px_) * 0.5f,
                                   Color{fg.rgb.red, fg.rgb.green, fg.rgb.blue, 255}, g))
                        glyphs_.push_back(g);
                }
            }
        }
    }

    void grid_for(int w, int h, int& rows, int& cols) const {
        rows = std::max(4,  (int)((h - 8) / cell_h_));
        cols = std::max(10, (int)((w - 8) / cell_w_));
    }

    bool start_shell() {
        vt_ = vterm_new(rows_, cols_);
        vterm_set_utf8(vt_, 1);
        screen_ = vterm_obtain_screen(vt_);
        vterm_screen_enable_altscreen(screen_, 1);   // vim/htop/less use the alt screen
        vterm_screen_reset(screen_, 1);
        vterm_output_set_callback(vt_, &EmbeddedTerminal::on_output, this);

        if (!pty_.spawn(rows_, cols_)) {
            vterm_free(vt_); vt_ = nullptr; screen_ = nullptr;
            ok_ = false;
            return false;
        }
        ok_ = true;
        dirty_ = true;
        return true;
    }

    void stop_shell() {
        pty_.shutdown();
        if (vt_) { vterm_free(vt_); vt_ = nullptr; screen_ = nullptr; }
        ok_ = false;
    }

    static void on_output(const char* s, size_t len, void* user) {
        static_cast<EmbeddedTerminal*>(user)->pty_.write_all(s, len);
    }

    Font font_{};
    std::vector<int>       cp_index_;
    std::vector<BgDraw>    bgs_;
    std::vector<GlyphDraw> glyphs_;
    bool dirty_ = true;
    bool font_loaded_ = false;
    float font_px_ = 15.0f;
    TermPTY pty_;
    VTerm* vt_ = nullptr;
    VTermScreen* screen_ = nullptr;

    int   rows_ = 20, cols_ = 60;
    float cell_w_ = 9.0f, cell_h_ = 19.0f;
    float px_ = 0, py_ = 0, pw_ = 0, ph_ = 0;
    bool  focused_ = false;
    Color accent_{77, 217, 166, 255};
    bool  ok_ = false;
};
