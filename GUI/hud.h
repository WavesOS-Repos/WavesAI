// ---------------------------------------------------------------------------
// hud.h — flat-shaded 2D HUD overlay (text + panel backgrounds).
//
// Deliberately trivial GL cost: one small orthographic-projected VAO/VBO,
// one tiny flat-color shader, no textures, no per-frame allocation (the
// vertex buffer is rebuilt only when the text actually changes, and even
// then it's a handful of quads — nothing like the raymarch pass). Draws
// happen *outside* the center-square scissor region so they never interact
// with the droplet's raymarch viewport.
// ---------------------------------------------------------------------------
#pragma once

#include <GL/glew.h>
#include <cstdio>
#include <string>
#include <vector>

#include "font5x7.h"

struct HudVertex { float x, y; float r, g, b, a; };

class HudRenderer {
public:
    void init() {
        static const char* vs_src = R"GLSL(
#version 330 core
layout(location = 0) in vec2 aPos;
layout(location = 1) in vec4 aColor;
uniform vec2 uScreenSize;
out vec4 vColor;
void main() {
    vec2 ndc = vec2(aPos.x / uScreenSize.x, aPos.y / uScreenSize.y) * 2.0 - 1.0;
    ndc.y = -ndc.y; // top-left origin, like screen coords
    gl_Position = vec4(ndc, 0.0, 1.0);
    vColor = aColor;
}
)GLSL";
        static const char* fs_src = R"GLSL(
#version 330 core
in vec4 vColor;
out vec4 FragColor;
void main() { FragColor = vColor; }
)GLSL";

        prog_ = link(vs_src, fs_src);
        loc_screen_ = glGetUniformLocation(prog_, "uScreenSize");

        glGenVertexArrays(1, &vao_);
        glGenBuffers(1, &vbo_);
        glBindVertexArray(vao_);
        glBindBuffer(GL_ARRAY_BUFFER, vbo_);
        glBufferData(GL_ARRAY_BUFFER, 0, nullptr, GL_DYNAMIC_DRAW);
        glEnableVertexAttribArray(0);
        glVertexAttribPointer(0, 2, GL_FLOAT, GL_FALSE, sizeof(HudVertex), (void*)0);
        glEnableVertexAttribArray(1);
        glVertexAttribPointer(1, 4, GL_FLOAT, GL_FALSE, sizeof(HudVertex), (void*)(2 * sizeof(float)));
        glBindVertexArray(0);
    }

    void begin_frame() { verts_.clear(); }

    // Solid rectangle, top-left origin, screen pixel coords.
    void rect(float x, float y, float w, float h, float r, float g, float b, float a) {
        HudVertex v0{x,     y,     r,g,b,a};
        HudVertex v1{x + w, y,     r,g,b,a};
        HudVertex v2{x + w, y + h, r,g,b,a};
        HudVertex v3{x,     y + h, r,g,b,a};
        push_quad(v0, v1, v2, v3);
    }

    // Text string using the embedded 5x7 font. scale=1 => 1px per glyph
    // pixel (5x7 physical), so scale=3 gives 15x21px glyphs, etc.
    void text(const std::string& s, float x, float y, float scale,
              float r, float g, float b, float a) {
        float cursor_x = x;
        const float glyph_w = 5.0f * scale;
        const float advance = glyph_w + scale; // 1px spacing between glyphs
        for (char c : s) {
            if (c == '\n') { continue; } // caller handles multi-line via separate calls
            if (c != ' ') {
                const Glyph5x7& g_ = font5x7_lookup(c);
                for (int col = 0; col < 5; col++) {
                    uint8_t bits = g_.col[col];
                    for (int row = 0; row < 7; row++) {
                        if (bits & (1 << row)) {
                            rect(cursor_x + col * scale, y + row * scale, scale, scale, r, g, b, a);
                        }
                    }
                }
            }
            cursor_x += advance;
        }
    }

    // Returns pixel width of a string at the given scale (for right/center align).
    static float text_width(const std::string& s, float scale) {
        const float advance = 5.0f * scale + scale;
        return s.empty() ? 0.0f : (advance * (float)s.size() - scale);
    }

    void end_frame_draw(int screen_w, int screen_h) {
        if (verts_.empty()) return;
        glUseProgram(prog_);
        glUniform2f(loc_screen_, (float)screen_w, (float)screen_h);
        glBindVertexArray(vao_);
        glBindBuffer(GL_ARRAY_BUFFER, vbo_);
        glBufferData(GL_ARRAY_BUFFER, verts_.size() * sizeof(HudVertex), verts_.data(), GL_DYNAMIC_DRAW);
        glEnable(GL_BLEND);
        glBlendFunc(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA);
        glDrawArrays(GL_TRIANGLES, 0, (GLsizei)verts_.size());
        glDisable(GL_BLEND);
        glBindVertexArray(0);
    }

    void destroy() {
        if (vbo_) glDeleteBuffers(1, &vbo_);
        if (vao_) glDeleteVertexArrays(1, &vao_);
        if (prog_) glDeleteProgram(prog_);
    }

private:
    void push_quad(const HudVertex& v0, const HudVertex& v1, const HudVertex& v2, const HudVertex& v3) {
        verts_.push_back(v0); verts_.push_back(v1); verts_.push_back(v2);
        verts_.push_back(v0); verts_.push_back(v2); verts_.push_back(v3);
    }

    static GLuint compile(GLenum type, const char* src) {
        GLuint s = glCreateShader(type);
        glShaderSource(s, 1, &src, nullptr);
        glCompileShader(s);
        GLint ok = 0;
        glGetShaderiv(s, GL_COMPILE_STATUS, &ok);
        if (!ok) {
            char log[2048];
            glGetShaderInfoLog(s, sizeof(log), nullptr, log);
            fprintf(stderr, "HUD shader compile error:\n%s\n", log);
        }
        return s;
    }

    static GLuint link(const char* vs, const char* fs) {
        GLuint v = compile(GL_VERTEX_SHADER, vs);
        GLuint f = compile(GL_FRAGMENT_SHADER, fs);
        GLuint prog = glCreateProgram();
        glAttachShader(prog, v);
        glAttachShader(prog, f);
        glLinkProgram(prog);
        GLint ok = 0;
        glGetProgramiv(prog, GL_LINK_STATUS, &ok);
        if (!ok) {
            char log[2048];
            glGetProgramInfoLog(prog, sizeof(log), nullptr, log);
            fprintf(stderr, "HUD program link error:\n%s\n", log);
        }
        glDeleteShader(v);
        glDeleteShader(f);
        return prog;
    }

    GLuint prog_ = 0, vao_ = 0, vbo_ = 0;
    GLint loc_screen_ = -1;
    std::vector<HudVertex> verts_;
};
