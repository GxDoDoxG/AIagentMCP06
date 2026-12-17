// game.js
// Breakout game -- WebGL version of Bounce.c
//   main menu -> TUTORIAL / FREE MODE / STAGES / MODIFY / EXIT
//
// uses the Common package: webgl-utils.js, initShaders.js, MV.js

"use strict";

// ===================== settings =====================
const GAME_TITLE = "MORE MORE BREAKOUT!";

// game screen ratio
const WORLD_W = 800.0;
const WORLD_H = 600.0;
const PI = Math.PI;

// bricks
const COLS = 10;
const BRICK_W = 70.0;
const BRICK_H = 22.0;
const GAP = 6.0;
const ROW_STEP = BRICK_H + GAP;     // distance between two rows
const TOP_Y = 540.0;
const MAX_BRICKS = 200;

// ball
const BALL_R = 9.0;

// lives
const START_LIVES = 3;

// free mode
const FREE_START_ROWS = 4;
const FREE_BALL_SPEED = 400.0;
const FREE_DROP_START = 2.0;        // falling speed at the start (px per second)
const FREE_DROP_ACCE = 0.025;       // falling speed + this every second
const FREE_DROP_MAX = 30.0;
const DANGER_GAP = 200.0;           // bricks lower than (paddle top + this) = game over

// Switch screens, modes and game states (C enum -> numbers)
const SCR_MENU = 0, SCR_STAGE_SELECT = 1, SCR_MODIFY = 2, SCR_GAME = 3, SCR_BYE = 4;
const MODE_TUTORIAL = 0, MODE_FREE = 1, MODE_STAGE = 2;
const READY = 0, PLAYING = 1, LEVEL_CLEAR = 2, WIN = 3, LOSE = 4;

let screen = SCR_MENU;
let mode = MODE_TUTORIAL;
let state = READY;
let selectedBtn = 0;                // which button is selected in a menu

// Game objects (C struct -> JS object)
const paddle = { x: WORLD_W / 2, y: 40.0, w: 120.0, h: 16.0, speed: 600.0 };
const ball = { x: 0.0, y: 0.0, r: BALL_R, vx: 0.0, vy: 0.0, speed: 380.0, stuck: true };
let bricks = [];                    // JS array grows by itself, bricks.length = brickCount

// play info
let lives = START_LIVES;
let score = 0;                      // how many bricks broken
let playTime = 0.0;                 // for free mode acceleration
let stage = 0;                      // current stage (0 = stage 1)
let hitsLeft = 0;                   // stage: paddle hits left
let outOfHits = false;              // lost because the hits ran out?
let freeTopY = TOP_Y;               // for free mode adding new row
let freeBest = 0;
let newBest = false;

// modify
let modBig = false, modFast = false, modBomb = false;



// ===================== maps =====================
// '.' = empty, letter = brick (color + sound)
const TUTORIAL = [
    "JJJJJJJJJJ",
    "MMMMMMMMMM",
    "HHHHHHHHHH",
    "AAAAAAAAAA",
    "ZZZZZZZZZZ",
];

const STAGE1 = [
    "MMMMMMMMMM",
    "HHHHHHHHHH",
    "AAAAAAAAAA",
];

const STAGE2 = [            // the old level 2
    "J..JJJJ..J",
    ".MMMMMMMM.",
    "H..H..H..H",
    "AAA....AAA",
    ".ZZZZZZZZ.",
];

const STAGE3 = [            // heart
    ".AA....AA.",
    "AAAA..AAAA",
    "AAAAAAAAAA",
    ".AAAAAAAA.",
    "..AAAAAA..",
    "...AAAA...",
    "....AA....",
];

const STAGE4 = [            // checker, falls slowly
    "J.J.J.J.J.",
    ".M.M.M.M.M",
    "H.H.H.H.H.",
    ".A.A.A.A.A",
    "Z.Z.Z.Z.Z.",
];

const STAGE5 = [            // pyramid, falls
    "....JJ....",
    "...MMMM...",
    "..HHHHHH..",
    ".AAAAAAAA.",
    "ZZZZZZZZZZ",
];

const STAGE6 = [            // finale
    "JJJJJJJJJJ",
    "MMMMMMMMMM",
    "HHHHHHHHHH",
    "AAAAAAAAAA",
    "ZZZZZZZZZZ",
    "JMHAZZAHMJ",
];

// stages: map, how many paddle hits, ball speed, falling speed (0 = don't fall)
const STAGES = [
    { map: STAGE1, hitLimit: 50, ballSpeed: 360.0, dropSpeed: 0.0 },
    { map: STAGE2, hitLimit: 45, ballSpeed: 390.0, dropSpeed: 0.0 },
    { map: STAGE3, hitLimit: 48, ballSpeed: 400.0, dropSpeed: 0.0 },
    { map: STAGE4, hitLimit: 36, ballSpeed: 410.0, dropSpeed: 1.8 },
    { map: STAGE5, hitLimit: 40, ballSpeed: 420.0, dropSpeed: 2.0 },
    { map: STAGE6, hitLimit: 62, ballSpeed: 440.0, dropSpeed: 1.5 },
];
const STAGE_COUNT = STAGES.length;

// stage records (only kept while the page is open)
const stagePlayed = new Array(STAGE_COUNT).fill(false);
const stageCleared = new Array(STAGE_COUNT).fill(false);
const stageBest = new Array(STAGE_COUNT).fill(0);   // fewest paddle hits (best score)
let unlockAll = false;

// free mode falling rows
const FREE_ROWS = [
    "JJJJJJJJJJ",
    "MM..MM..MM",
    ".HHHHHHHH.",
    "A.A.A.A.A.",
    ".Z.Z.Z.Z.Z",
    "JJ..MM..HH",
    "..AAAAAA..",
    "ZZZ....ZZZ",
    "M.H.A.Z.J.",
];



// ===================== colors =====================
// (C RGBColor struct -> [r, g, b])
const SelectedBtnRGB = [0.533, 0.867, 0.267];
const DisableBtnRGB  = [0.20, 0.21, 0.25];
const EnableBtnRGB   = [0.16, 0.19, 0.30];

const SelectedBtnOutlineRGB   = [1.0, 1.0, 1.0];
const UnselectedBtnOutlineRGB = [0.35, 0.40, 0.55];

const SelectedBtnTextRGB = [0.08, 0.10, 0.15];
const DisableBtnTextRGB  = [0.50, 0.52, 0.56];
const EnableBtnTextRGB   = [0.90, 0.92, 0.97];

const BoomRGB = [1.0, 0.85, 0.4];

const MinoriRGB  = [1.0, 0.8, 0.667];
const HarukaRGB  = [0.6, 0.8, 1.0];
const AiriRGB    = [1.0, 0.667, 0.8];
const ShizukuRGB = [0.6, 0.933, 0.867];
const MMJRGB     = [0.533, 0.867, 0.267];



// ===================== audio =====================
// put the .wav files in the sfx folder next to index.html
const SFX_DIR = "sfx/";

const AIRI_SOUNDS   = ["airi_a.wav", "airi_b.wav"];
const HARUKA_SOUNDS = ["haruka_a.wav", "haruka_b.wav", "haruka_c.wav"];
const MINORI_SOUNDS = ["minori_a.wav", "minori_b.wav"];
const UGLY_SOUNDS   = ["shizuku.wav"];
const MMJ_SOUNDS    = ["mmj_1.wav", "mmj_2.wav", "mmj_3.wav", "mmj_4.wav"];

const HIT_SOUNDS = ["hit1.wav", "hit2.wav", "hit3.wav", "hit4.wav", "hit5.wav"];
let hit_idx = 0;
const SFX_LAUNCH    = "launch.wav";
const SFX_PADDLE    = "paddle.wav";
const SFX_LOSE_BALL = "lose_ball.wav";
const SFX_GAMEOVER  = "gameover.wav";
const SFX_CLEAR     = "clear.wav";
const SFX_WIN       = "win.wav";
const SFX_BOMB      = "bomb.wav";
const SFX_MENU_MOVE = "hit1.wav";
const SFX_MENU_OK   = "paddle.wav";

const sounds = {};      // file name -> loaded <audio> (null = file missing)

// load a sound once; later calls get the same one
function loadSound(file)
{
    if (!(file in sounds))
    {
        const a = new Audio(SFX_DIR + file);
        a.preload = "auto";
        a.addEventListener("error", function () {
            sounds[file] = null;                       // remember it's missing, only complain once
            console.warn("can't open sound file: " + SFX_DIR + file);
        });
        sounds[file] = a;
    }
    return sounds[file];
}

// load every sound before the game starts (no lag on the first play)
function initSfx()
{
    const all = [].concat(AIRI_SOUNDS, HARUKA_SOUNDS, MINORI_SOUNDS, UGLY_SOUNDS, MMJ_SOUNDS, HIT_SOUNDS,
        [SFX_LAUNCH, SFX_PADDLE, SFX_LOSE_BALL, SFX_GAMEOVER, SFX_CLEAR, SFX_WIN, SFX_BOMB]);
    for (const f of all) loadSound(f);
}

// play a sound; a copy is played each time, so sounds can overlap
function playSfx(file)
{
    const s = loadSound(file);
    if (!s) return;
    const copy = s.cloneNode();
    copy.play().catch(function () {});   // the browser blocks sound until the first click / key, just ignore
}

function playBrickSfx(kind)
{
    switch (kind)
    {
        case 'M': playSfx(MINORI_SOUNDS[randInt(MINORI_SOUNDS.length)]); break;
        case 'H': playSfx(HARUKA_SOUNDS[randInt(HARUKA_SOUNDS.length)]); break;
        case 'A': playSfx(AIRI_SOUNDS[randInt(AIRI_SOUNDS.length)]);     break;
        case 'Z': playSfx(UGLY_SOUNDS[randInt(UGLY_SOUNDS.length)]);     break;
        case 'J': playSfx(MMJ_SOUNDS[randInt(MMJ_SOUNDS.length)]);       break;
    }
}

function playHitSfx()
{
    playSfx(HIT_SOUNDS[hit_idx++ % HIT_SOUNDS.length]);
}



// ===================== tools =====================
// get val in a interval
function clampf(v, lo, hi) { return v < lo ? lo : (v > hi ? hi : v); }

// get positive float
function absf(v) { return v < 0 ? -v : v; }

// 0 ~ n-1 (like rand() % n)
function randInt(n) { return Math.floor(Math.random() * n); }

// get the danger line height
function dangerY()
{
    return paddle.y + paddle.h / 2 + DANGER_GAP;
}

// detect is position in a rectangle
function inRect(px, py, cx, cy, w, h)
{
    return px > cx - w / 2 && px < cx + w / 2 && py > cy - h / 2 && py < cy + h / 2;
}



// ===================== WebGL drawing =====================
let gl;
let vPosition, uModelView, uProjection, uColor;
let squareBuf, circleBuf;
let curColor = [1.0, 1.0, 1.0, 1.0];   // like the current glColor

let glCanvas, textCanvas, ctx;          // ctx = 2D context for text

function initGL()
{
    glCanvas = document.getElementById("gl-canvas");
    gl = WebGLUtils.setupWebGL(glCanvas);
    if (!gl) { alert("WebGL isn't available"); return false; }

    const program = initShaders(gl, "vertex-shader", "fragment-shader");
    gl.useProgram(program);

    vPosition   = gl.getAttribLocation(program, "vPosition");
    uModelView  = gl.getUniformLocation(program, "uModelView");
    uProjection = gl.getUniformLocation(program, "uProjection");
    uColor      = gl.getUniformLocation(program, "uColor");
    gl.enableVertexAttribArray(vPosition);

    // unit square (center 0,0, size 1x1): the old drawUnitSquare
    squareBuf = makeBuffer([
        vec2(-0.5, -0.5),
        vec2( 0.5, -0.5),
        vec2( 0.5,  0.5),
        vec2(-0.5,  0.5)
    ]);

    // unit circle (radius 1): the old drawUnitCircle
    const pts = [vec2(0.0, 0.0)];
    for (let i = 0; i <= 32; i++)
    {
        const a = 2.0 * PI * i / 32;
        pts.push(vec2(Math.cos(a), Math.sin(a)));
    }
    circleBuf = makeBuffer(pts);

    // camera: world 0~800 x 0~600, the old glOrtho
    gl.uniformMatrix4fv(uProjection, false, flatten(ortho(0.0, WORLD_W, 0.0, WORLD_H, -1.0, 1.0)));

    // let alpha work (for the explosion), the old glEnable(GL_BLEND)
    gl.enable(gl.BLEND);
    gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);
    gl.clearColor(0.04, 0.05, 0.08, 1.0);

    textCanvas = document.getElementById("text-canvas");
    ctx = textCanvas.getContext("2d");
    return true;
}

// send points to the GPU once, draw them many times
function makeBuffer(points)
{
    const buf = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, buf);
    gl.bufferData(gl.ARRAY_BUFFER, flatten(points), gl.STATIC_DRAW);
    buf.count = points.length;
    return buf;
}

// MV.js has two functions called scale(); the second one (for vectors) replaces
// the first one (matrix), so we make the scale matrix ourselves
function scaleMatrix(x, y, z)
{
    const m = mat4();
    m[0][0] = x;
    m[1][1] = y;
    m[2][2] = z;
    return m;
}

// draw a unit shape moved by modelView with the current color
function drawShape(buf, primitive, modelView)
{
    gl.bindBuffer(gl.ARRAY_BUFFER, buf);
    gl.vertexAttribPointer(vPosition, 2, gl.FLOAT, false, 0, 0);
    gl.uniformMatrix4fv(uModelView, false, flatten(modelView));
    gl.uniform4fv(uColor, new Float32Array(curColor));
    gl.drawArrays(primitive, 0, buf.count);
}

// like glColor3f / glColor4f
function setColor(r, g, b, a)
{
    curColor = [r, g, b, a === undefined ? 1.0 : a];
}

function setColorRGB(c) { setColor(c[0], c[1], c[2]); }

// draw a rectangle: T * S * unit square
function drawRect(cx, cy, w, h)
{
    drawShape(squareBuf, gl.TRIANGLE_FAN, mult(translate(cx, cy, 0.0), scaleMatrix(w, h, 1.0)));
}

// draw only the border of a rectangle
function drawRectOutline(cx, cy, w, h)
{
    drawShape(squareBuf, gl.LINE_LOOP, mult(translate(cx, cy, 0.0), scaleMatrix(w, h, 1.0)));
}

// draw a circle
function drawCircle(cx, cy, r)
{
    drawShape(circleBuf, gl.TRIANGLE_FAN, mult(translate(cx, cy, 0.0), scaleMatrix(r, r, 1.0)));
}

// WebGL has no glLineStipple / thick lines, so the dashed line is small rectangles
function drawDangerLine()
{
    const y = dangerY();
    setColor(1.0, 0.3, 0.4);
    for (let x = 0; x < WORLD_W; x += 48)          // 24 drawn, 24 empty
        drawRect(x + 12, y, 24, 2);
}



// ===================== text (2D canvas on top) =====================
const FONT = "18px Helvetica, Arial, sans-serif";   // like GLUT_BITMAP_HELVETICA_18

function cssColor(c)
{
    return "rgba(" + Math.round(c[0] * 255) + "," + Math.round(c[1] * 255) + "," +
           Math.round(c[2] * 255) + "," + c[3] + ")";
}

// draw texts, (x, y) = left end of the baseline in world position
function drawText(x, y, s)
{
    ctx.font = FONT;
    ctx.fillStyle = cssColor(curColor);
    ctx.fillText(s, x, WORLD_H - y);              // canvas y goes down, world y goes up
}

// text width in world units
function textWidth(s)
{
    ctx.font = FONT;
    return ctx.measureText(s).width;
}

// text whose middle is at cx
function drawTextCenterAt(cx, y, s)
{
    drawText(cx - textWidth(s) / 2, y, s);
}

// draw texts at center
function drawTextCentered(y, s)
{
    drawTextCenterAt(WORLD_W / 2, y, s);
}

// text whose right end is at x
function drawTextRight(x, y, s)
{
    drawText(x - textWidth(s), y, s);
}

// big title text (the old drawStrokeText), its middle at cx
function drawStrokeText(cx, y, scale, s)
{
    ctx.font = "bold " + Math.round(scale * 130) + "px 'Trebuchet MS', 'Segoe UI', Arial, sans-serif";
    ctx.fillStyle = cssColor(curColor);
    const w = ctx.measureText(s).width;
    ctx.fillText(s, cx - w / 2, WORLD_H - y);
}

// draw button
function drawButton(cx, cy, w, h, label, selected, enabled)
{
    if (!enabled)      setColorRGB(DisableBtnRGB);
    else if (selected) setColorRGB(SelectedBtnRGB);
    else               setColorRGB(EnableBtnRGB);
    drawRect(cx, cy, w, h);

    if (selected) setColorRGB(SelectedBtnOutlineRGB);
    else          setColorRGB(UnselectedBtnOutlineRGB);
    drawRectOutline(cx, cy, w, h);

    if (!enabled)      setColorRGB(DisableBtnTextRGB);
    else if (selected) setColorRGB(SelectedBtnTextRGB);
    else               setColorRGB(EnableBtnTextRGB);
    drawTextCenterAt(cx, cy - 6.0, label);          // -6: put the letters in the middle
}

// get brick's color by tags
function brickColor(c)
{
    switch (c)
    {
        case 'M': return MinoriRGB;
        case 'H': return HarukaRGB;
        case 'A': return AiriRGB;
        case 'Z': return ShizukuRGB;
        case 'J': return MMJRGB;
        default:  console.log("You shouldn't see this!"); return [1.0, 1.0, 1.0];
    }
}



// ===================== explosion effect for bomb ball =====================
const MAX_BOOMS = 4;
const BOOM_TIME = 0.35;

const booms = [];                   // { x, y, t }  t = time left
for (let i = 0; i < MAX_BOOMS; i++) booms.push({ x: 0, y: 0, t: 0 });

// 1 ~ 4 small booms around (x, y)
function addBoom(x, y)
{
    const BoomRangeX = 60, BoomRangeY = 16;
    const BoomTotal = randInt(4) + 1;
    let BoomCnt = 0;
    for (let i = 0; i < MAX_BOOMS && BoomCnt < BoomTotal; i++)
    {
        if (booms[i].t <= 0.0)
        {
            booms[i].x = x - BoomRangeX / 2 + randInt(BoomRangeX);
            booms[i].y = y - BoomRangeY / 2 + randInt(BoomRangeY);
            booms[i].t = BOOM_TIME;
            BoomCnt++;
        }
    }
}

function updateBooms(dt)
{
    for (const b of booms)
        if (b.t > 0.0) b.t -= dt;
}

function drawBooms()
{
    for (const b of booms)
    {
        if (b.t <= 0.0) continue;
        const k = b.t / BOOM_TIME;                              // 1 -> 0
        setColor(BoomRGB[0], BoomRGB[1], BoomRGB[2], 0.5 * k);  // fades out
        drawCircle(b.x, b.y, 15.0 + (1.0 - k) * 35.0);          // grows
    }
}



// ===================== game =====================

// launch the ball and start playing
function launchBall()
{
    const a = (randInt(61) - 30) * PI / 180;   // random direction start
    // sin^2 + cos^2 = 1 => * speed = same speed in any direction
    ball.vx = ball.speed * Math.sin(a);
    ball.vy = ball.speed * Math.cos(a);
    ball.stuck = false;
    state = PLAYING;
    playSfx(SFX_LAUNCH);
}

// reset and stop the ball
function resetBall()
{
    ball.stuck = true;
    ball.vx = ball.vy = 0.0;
}

// add a row of bricks at height y
function addRow(row, y)
{
    const left = (WORLD_W - (COLS * BRICK_W + (COLS - 1) * GAP)) / 2;
    for (let c = 0; c < COLS && c < row.length; c++)
    {
        if (row[c] === '.') continue;
        if (bricks.length >= MAX_BRICKS) return;
        const col = brickColor(row[c]);
        bricks.push({
            x: left + c * (BRICK_W + GAP) + BRICK_W / 2,
            y: y,
            w: BRICK_W,
            h: BRICK_H,
            r: col[0], g: col[1], b: col[2],
            alive: true,
            kind: row[c]
        });
    }
}

// load whole map row by row
function loadMap(rows)
{
    bricks = [];
    for (let r = 0; r < rows.length; r++)
        addRow(rows[r], TOP_Y - r * ROW_STEP);
}

// throw away broken bricks so the array doesn't keep growing (free mode)
function compactBricks()
{
    bricks = bricks.filter(function (b) { return b.alive; });
}

// start playing: tutorial / free mode / stage s
function startGame(m, s)
{
    let speed;

    mode = m;
    stage = s;
    screen = SCR_GAME;
    lives = START_LIVES;
    score = 0;
    playTime = 0.0;
    outOfHits = false;
    newBest = false;
    keyLeft = keyRight = false;
    for (const b of booms) b.t = 0.0;

    if (m === MODE_TUTORIAL)
    {
        loadMap(TUTORIAL);
        speed = 380.0;
    }
    else if (m === MODE_FREE)
    {
        bricks = [];
        for (let r = 0; r < FREE_START_ROWS; r++)
            addRow(FREE_ROWS[randInt(FREE_ROWS.length)], TOP_Y - r * ROW_STEP);
        freeTopY = TOP_Y;
        speed = FREE_BALL_SPEED;
    }
    else
    {
        loadMap(STAGES[s].map);
        hitsLeft = STAGES[s].hitLimit;
        stagePlayed[s] = true;
        speed = STAGES[s].ballSpeed;
    }

    // modify
    ball.r = modBig ? BALL_R * 2 : BALL_R;
    ball.speed = modFast ? speed * 2 : speed;

    paddle.x = WORLD_W / 2;
    resetBall();
    state = READY;
}

// update the bricks array current still alive
function aliveCount()
{
    let n = 0;
    for (const b of bricks)
        if (b.alive) n++;
    return n;
}

// check hitting a rectangle, also return the direction should change
// (C used float* nx, ny; JS returns an object instead, null = no hit)
function hitRect(cx, cy, w, h)
{
    const px = clampf(ball.x, cx - w / 2, cx + w / 2);
    const py = clampf(ball.y, cy - h / 2, cy + h / 2);
    const dx = ball.x - px, dy = ball.y - py;
    if (dx * dx + dy * dy > ball.r * ball.r) return null;

    if (absf(dx) > absf(dy))
        return { nx: (dx > 0) ? 1.0 : -1.0, ny: 0.0 };
    else if (absf(dx) < absf(dy))
        return { nx: 0.0, ny: (dy > 0) ? 1.0 : -1.0 };
    else
        return { nx: 0.0, ny: (ball.vy > 0) ? -1.0 : 1.0 };
}

// how fast bricks fall now (0 = they don't)
function dropSpeed()
{
    if (mode === MODE_FREE)
    {
        const v = FREE_DROP_START + FREE_DROP_ACCE * playTime;   // faster and faster
        return v > FREE_DROP_MAX ? FREE_DROP_MAX : v;
    }
    if (mode === MODE_STAGE) return STAGES[stage].dropSpeed;
    return 0.0;
}

function gameOver(noHits)
{
    state = LOSE;
    outOfHits = noHits;
    if (mode === MODE_FREE && score > freeBest)
    {
        freeBest = score;
        newBest = true;
    }
    playSfx(SFX_GAMEOVER);
}

// the ball fell down
function ballLost()
{
    resetBall();
    if (mode === MODE_TUTORIAL)                     // tutorial: unlimited lives
    {
        playSfx(SFX_LOSE_BALL);
        state = READY;
        return;
    }
    if (mode === MODE_STAGE && hitsLeft <= 0)       // no hits left = stage failed
    {
        gameOver(true);
        return;
    }
    lives--;
    if (lives <= 0) gameOver(false);
    else
    {
        playSfx(SFX_LOSE_BALL);
        state = READY;
    }
}

// all bricks broken (tutorial / stage)
function stageClear()
{
    if (mode === MODE_STAGE)
    {
        const used = STAGES[stage].hitLimit - hitsLeft;
        if (!stageCleared[stage] || used < stageBest[stage]) stageBest[stage] = used;
        stageCleared[stage] = true;                 // next stage unlocked
        state = (stage === STAGE_COUNT - 1) ? WIN : LEVEL_CLEAR;
        playSfx(state === WIN ? SFX_WIN : SFX_CLEAR);
    }
    else
    {
        state = LEVEL_CLEAR;
        playSfx(SFX_WIN);
    }
}

// the ball broke brick b
function hitBrick(b)
{
    b.alive = false;
    score++;
    playBrickSfx(b.kind);

    if (modBomb)            // bomb ball: the 8 bricks around it break too
    {
        for (const o of bricks)
        {
            if (!o.alive) continue;
            if (absf(o.x - b.x) < (BRICK_W + GAP) * 1.5 && absf(o.y - b.y) < ROW_STEP * 1.5)
            {
                o.alive = false;
                score++;
            }
        }
        addBoom(b.x, b.y);
        playSfx(SFX_BOMB);
    }
}

// free mode: add a new row at the top when there is room
function trySpawnFreeRow()
{
    const y = freeTopY + ROW_STEP;          // where the next row goes (right above the newest row)
    if (y > TOP_Y) return;                  // no room yet

    // wait until the ball is not where the new row will be
    if (ball.y + ball.r > y - BRICK_H / 2 - GAP && ball.y - ball.r < y + BRICK_H / 2 + GAP) return;

    compactBricks();
    addRow(FREE_ROWS[randInt(FREE_ROWS.length)], y);
    freeTopY = y;
}

function update(dt)
{
    updateBooms(dt);
    if (screen !== SCR_GAME) return;

    if (keyLeft) paddle.x -= paddle.speed * dt;
    if (keyRight) paddle.x += paddle.speed * dt;
    paddle.x = clampf(paddle.x, paddle.w / 2, WORLD_W - paddle.w / 2); // paddle stay in gameframe

    if (state === READY)
    {
        ball.x = paddle.x;
        ball.y = paddle.y + paddle.h / 2 + ball.r;
        return;
    }
    if (state !== PLAYING) return;

    playTime += dt;

    // falling bricks (free mode, some stages)
    const drop = dropSpeed();
    if (drop > 0.0)
    {
        for (const b of bricks)
        {
            b.y -= drop * dt;
            if (b.alive && b.y - b.h / 2 < dangerY())
            {
                gameOver(false);
                return;
            }
        }
        if (mode === MODE_FREE)
        {
            freeTopY -= drop * dt;
            trySpawnFreeRow();
        }
    }

    let steps = Math.ceil(ball.speed * dt / (ball.r * 0.5));
    if (steps < 1) steps = 1;
    const h = dt / steps;
    // check time unit by steps instead of per frame second for more precise check
    // only the last move will be draw
    for (let s = 0; s < steps; s++)
    {
        ball.x += ball.vx * h;
        ball.y += ball.vy * h;

        // ball's bound
        if (ball.x - ball.r < 0)
        {
            ball.x = ball.r;
            ball.vx = absf(ball.vx);
            playHitSfx();
        }
        if (ball.x + ball.r > WORLD_W)
        {
            ball.x = WORLD_W - ball.r;
            ball.vx = -absf(ball.vx);
            playHitSfx();
        }
        // ball dead if too low
        if (ball.y + ball.r < 0)
        {
            ballLost();
            return;
        }
        if (ball.y + ball.r > WORLD_H)
        {
            ball.y = WORLD_H - ball.r;
            ball.vy = -absf(ball.vy);
            playHitSfx();
        }

        // if hit paddle (stage: only while hits are left)
        const canHit = (mode !== MODE_STAGE || hitsLeft > 0);
        if (canHit && ball.vy < 0 && hitRect(paddle.x, paddle.y, paddle.w, paddle.h))
        {
            const t = clampf((ball.x - paddle.x) / (paddle.w / 2), -1.0, 1.0);
            const a = t * 60.0 * PI / 180;    // -60 ~ 60
            // new direction
            ball.vx = ball.speed * Math.sin(a);
            ball.vy = ball.speed * Math.cos(a);
            ball.y = paddle.y + paddle.h / 2 + ball.r;
            if (mode === MODE_STAGE) hitsLeft--;
            playSfx(SFX_PADDLE);
        }

        // if hit brick
        for (const b of bricks)
        {
            if (!b.alive) continue;
            const n = hitRect(b.x, b.y, b.w, b.h);
            if (n)
            {
                if (n.nx !== 0) ball.vx = n.nx * absf(ball.vx);
                if (n.ny !== 0) ball.vy = n.ny * absf(ball.vy);
                hitBrick(b);
                break;  // dt is small so won't broken
            }
        }
    }

    // all bricks broken (free mode never ends this way)
    if (mode !== MODE_FREE && aliveCount() === 0) stageClear();
}



// ===================== menus =====================
const MENU_ITEMS = ["TUTORIAL", "FREE MODE", "STAGES", "MODIFY", "EXIT"];
const MENU_COUNT = MENU_ITEMS.length;
const MENU_W = 300.0;
const MENU_H = 46.0;
const MENU_TOP = 330.0;             // y of the first button
const MENU_STEP = 60.0;             // distance between buttons

const MOD_NAMES = ["BIG BALL x2", "FAST BALL x2", "BOMB BALL"];
const MOD_INFO = [
    "The ball becomes twice as big.",
    "The ball moves twice as fast.",
    "Breaking a brick also breaks the bricks around it."
];
const MOD_COUNT = MOD_NAMES.length;

const STAGE_COLS = 3;
const STAGE_BTN_W = 190.0;
const STAGE_BTN_H = 110.0;

// read / change one modify option (C used bool* pointers)
function getMod(i)
{
    if (i === 0) return modBig;
    if (i === 1) return modFast;
    return modBomb;
}

function toggleMod(i)
{
    if (i === 0) modBig = !modBig;
    else if (i === 1) modFast = !modFast;
    else modBomb = !modBomb;
}

function stageUnlocked(i)
{
    return unlockAll || i === 0 || stageCleared[i - 1];
}

function goScreen(s)
{
    screen = s;
    selectedBtn = 0;
    keyLeft = keyRight = false;
    if (s === SCR_STAGE_SELECT)         // start on the newest unlocked stage
    {
        for (let i = 0; i < STAGE_COUNT; i++)
            if (stageUnlocked(i) && !stageCleared[i]) { selectedBtn = i; break; }
    }
}

// leave a game with ESC
function leaveGame()
{
    goScreen(mode === MODE_STAGE ? SCR_STAGE_SELECT : SCR_MENU);
    if (mode === MODE_STAGE) selectedBtn = stage;
}

function itemCount()
{
    if (screen === SCR_MENU) return MENU_COUNT;
    if (screen === SCR_STAGE_SELECT) return STAGE_COUNT + 2;   // stages + BACK + UNLOCK ALL
    if (screen === SCR_MODIFY) return MOD_COUNT + 1;           // toggles + BACK
    return 0;
}

// where is button i on this screen -> { cx, cy, w, h }
function itemRect(i)
{
    if (screen === SCR_STAGE_SELECT)
    {
        if (i < STAGE_COUNT)
        {
            const c = i % STAGE_COLS, r = Math.floor(i / STAGE_COLS);
            return { cx: WORLD_W / 2 + (c - (STAGE_COLS - 1) / 2) * 220.0,
                     cy: 380.0 - r * 140.0, w: STAGE_BTN_W, h: STAGE_BTN_H };
        }
        if (i === STAGE_COUNT)          // BACK, bottom left
            return { cx: 110.0, cy: 50.0, w: 160.0, h: 44.0 };
        return { cx: WORLD_W - 130.0, cy: 50.0, w: 220.0, h: 44.0 };   // UNLOCK ALL, bottom right
    }
    // main menu / modify: a list in the middle
    return { cx: WORLD_W / 2, cy: MENU_TOP - i * MENU_STEP, w: MENU_W, h: MENU_H };
}

// which button is at (wx, wy), -1 = none
function itemAt(wx, wy)
{
    for (let i = 0; i < itemCount(); i++)
    {
        const b = itemRect(i);
        if (inRect(wx, wy, b.cx, b.cy, b.w, b.h)) return i;
    }
    return -1;
}

// keyboard: move the selection (dy = +1 is down)
function moveSel(dx, dy)
{
    const n = itemCount(), old = selectedBtn;
    if (n === 0) return;

    if (screen === SCR_STAGE_SELECT)
    {
        if (selectedBtn < STAGE_COUNT)                  // in the stage grid
        {
            let next = selectedBtn + dx + dy * STAGE_COLS;
            if (dy > 0 && next >= STAGE_COUNT)          // went below the grid
                next = (selectedBtn % STAGE_COLS < Math.floor(STAGE_COLS / 2)) ? STAGE_COUNT : STAGE_COUNT + 1;
            if (next < 0) next = 0;
            if (dy <= 0 && next >= STAGE_COUNT) next = STAGE_COUNT - 1;
            selectedBtn = next;
        }
        else                                            // on BACK / UNLOCK ALL
        {
            if (dy < 0)
                selectedBtn = (selectedBtn === STAGE_COUNT)
                    ? Math.floor((STAGE_COUNT - 1) / STAGE_COLS) * STAGE_COLS
                    : STAGE_COUNT - 1;
            else if (dx < 0) selectedBtn = STAGE_COUNT;
            else if (dx > 0) selectedBtn = STAGE_COUNT + 1;
        }
    }
    else selectedBtn = (selectedBtn + dy + n) % n;      // list: go around

    if (selectedBtn !== old) playSfx(SFX_MENU_MOVE);
}

// ENTER / click on button i
function activate(i)
{
    if (i < 0) return;

    if (screen === SCR_MENU)
    {
        playSfx(SFX_MENU_OK);
        if      (i === 0) startGame(MODE_TUTORIAL, 0);
        else if (i === 1) startGame(MODE_FREE, 0);
        else if (i === 2) goScreen(SCR_STAGE_SELECT);
        else if (i === 3) goScreen(SCR_MODIFY);
        else goScreen(SCR_BYE);         // a web page can't close itself, so show a goodbye screen
    }
    else if (screen === SCR_STAGE_SELECT)
    {
        if (i < STAGE_COUNT)
        {
            if (stageUnlocked(i)) { playSfx(SFX_MENU_OK); startGame(MODE_STAGE, i); }
            else playSfx(SFX_LOSE_BALL);            // locked
        }
        else if (i === STAGE_COUNT) { playSfx(SFX_MENU_OK); goScreen(SCR_MENU); }
        else
        {
            unlockAll = true;
            playSfx(SFX_CLEAR);
        }
    }
    else if (screen === SCR_MODIFY)
    {
        playSfx(SFX_MENU_OK);
        if (i < MOD_COUNT) toggleMod(i);    // ON <-> OFF
        else goScreen(SCR_MENU);
    }
}



// ===================== drawing screens =====================

function drawMenu()
{
    const kinds = "JMHAZ";

    setColorRGB(MMJRGB);
    drawStrokeText(WORLD_W / 2, 450.0, 0.40, GAME_TITLE);

    // a row of little bricks under the title
    for (let i = 0; i < 5; i++)
    {
        setColorRGB(brickColor(kinds[i]));
        drawRect(WORLD_W / 2 + (i - 2) * 80.0, 405.0, 64.0, 16.0);
    }

    for (let i = 0; i < MENU_COUNT; i++)
    {
        const b = itemRect(i);
        drawButton(b.cx, b.cy, b.w, b.h, MENU_ITEMS[i], i === selectedBtn, true);
    }

    setColor(0.55, 0.60, 0.70);
    drawTextCentered(18.0, "W/S or arrow keys + ENTER, or use the mouse");
}

function drawStageSelect()
{
    setColor(0.90, 0.92, 0.97);
    drawStrokeText(WORLD_W / 2, 490.0, 0.30, "SELECT STAGE");

    for (let i = 0; i < STAGE_COUNT; i++)
    {
        const open = stageUnlocked(i);
        const b = itemRect(i);
        drawButton(b.cx, b.cy, b.w, b.h, "", i === selectedBtn, open);

        // text color like drawButton
        if (!open)                  setColorRGB(DisableBtnTextRGB);
        else if (i === selectedBtn) setColorRGB(SelectedBtnTextRGB);
        else                        setColorRGB(EnableBtnTextRGB);

        drawTextCenterAt(b.cx, b.cy + 18.0, "STAGE " + (i + 1));

        if (!open)                drawTextCenterAt(b.cx, b.cy - 10.0, "LOCKED");
        else if (stageCleared[i]) drawTextCenterAt(b.cx, b.cy - 10.0, "CLEAR!");
        else if (stagePlayed[i])  drawTextCenterAt(b.cx, b.cy - 10.0, "PLAYED");
        else                      drawTextCenterAt(b.cx, b.cy - 10.0, "NEW");

        const info = stageCleared[i] ? "BEST " + stageBest[i] + " hits" : STAGES[i].hitLimit + " hits";
        if (open) drawTextCenterAt(b.cx, b.cy - 36.0, info);
    }

    let b = itemRect(STAGE_COUNT);
    drawButton(b.cx, b.cy, b.w, b.h, "BACK", selectedBtn === STAGE_COUNT, true);
    b = itemRect(STAGE_COUNT + 1);
    drawButton(b.cx, b.cy, b.w, b.h, unlockAll ? "ALL UNLOCKED" : "UNLOCK ALL", selectedBtn === STAGE_COUNT + 1, true);

    setColor(0.55, 0.60, 0.70);
    drawTextCentered(44.0, "ENTER: play   ESC: back");
}

function drawModify()
{
    setColor(0.90, 0.92, 0.97);
    drawStrokeText(WORLD_W / 2, 440.0, 0.36, "MODIFY");

    for (let i = 0; i < MOD_COUNT; i++)
    {
        const on = getMod(i);
        const b = itemRect(i);
        drawButton(b.cx, b.cy, b.w, b.h, MOD_NAMES[i] + " : " + (on ? "ON" : "OFF"), i === selectedBtn, true);

        // a light on the right: green = ON
        if (on) setColorRGB(MMJRGB);
        else    setColor(0.30, 0.32, 0.38);
        drawCircle(b.cx + b.w / 2 + 24.0, b.cy, 9.0);
    }
    const b = itemRect(MOD_COUNT);
    drawButton(b.cx, b.cy, b.w, b.h, "BACK", selectedBtn === MOD_COUNT, true);

    setColor(0.75, 0.80, 0.90);
    if (selectedBtn < MOD_COUNT) drawTextCentered(60.0, MOD_INFO[selectedBtn]);
    setColor(0.55, 0.60, 0.70);
    drawTextCentered(18.0, "ENTER / click: ON or OFF   ESC: back");
}

// EXIT: a web page can't close its own tab
function drawBye()
{
    setColorRGB(MMJRGB);
    drawStrokeText(WORLD_W / 2, 330.0, 0.36, "THANKS FOR PLAYING!");
    setColor(0.75, 0.80, 0.90);
    drawTextCentered(270.0, "You can close this tab now.");
    setColor(0.55, 0.60, 0.70);
    drawTextCentered(240.0, "Press any key or click to go back to the menu");
}

function drawGame()
{
    for (const b of bricks)
    {
        if (!b.alive) continue;
        setColor(b.r, b.g, b.b);
        drawRect(b.x, b.y, b.w, b.h);
    }

    if (dropSpeed() > 0.0) drawDangerLine();
    drawBooms();

    // control bar
    setColor(0.86, 0.89, 0.96);
    drawRect(paddle.x, paddle.y, paddle.w, paddle.h);

    // player's ball
    if (state === READY || state === PLAYING)
    {
        setColor(1.0, 1.0, 1.0);
        drawCircle(ball.x, ball.y, ball.r);
    }

    // ---- top bar ----
    setColor(0.75, 0.80, 0.90);
    if (mode === MODE_TUTORIAL)  drawText(16.0, WORLD_H - 28.0, "TUTORIAL");
    else if (mode === MODE_FREE) drawText(16.0, WORLD_H - 28.0, "FREE MODE");
    else                         drawText(16.0, WORLD_H - 28.0, "STAGE " + (stage + 1));

    if (mode === MODE_FREE)
        drawTextCentered(WORLD_H - 28.0, "SCORE " + score + "    TIME " + Math.floor(playTime) + "s    BEST " + freeBest);
    if (mode === MODE_STAGE)
    {
        if (hitsLeft <= 3) setColor(1.0, 0.45, 0.5);     // red when almost out
        drawTextCentered(WORLD_H - 28.0, hitsLeft > 0 ? "HITS " + hitsLeft : "NO HITS LEFT!");
    }

    // lives: little circles at the top right
    if (mode !== MODE_TUTORIAL)
    {
        for (let i = 0; i < START_LIVES; i++)
        {
            if (i < lives) setColor(1.0, 0.55, 0.7);
            else           setColor(0.25, 0.27, 0.33);
            drawCircle(WORLD_W - 24.0 - i * 24.0, WORLD_H - 22.0, 8.0);
        }
    }

    // ---- bottom ----
    if (modBig || modFast || modBomb)
    {
        setColorRGB(MMJRGB);
        drawText(12.0, 10.0, (modBig ? "BIG " : "") + (modFast ? "FAST " : "") + (modBomb ? "BOMB" : ""));
    }
    setColor(0.55, 0.60, 0.70);
    if (mode === MODE_TUTORIAL) drawTextRight(WORLD_W - 12.0, 10.0, "Press N to exit");
    else                        drawTextRight(WORLD_W - 12.0, 10.0, "ESC: back");

    // ---- messages ----
    const y1 = WORLD_H * 0.35, y2 = y1 - 30.0;
    setColor(1.0, 0.85, 0.35);
    switch (state)
    {
    case READY:
        drawTextCentered(y1, "Press SPACE or click to launch");
        if (mode === MODE_TUTORIAL)
        {
            setColor(0.75, 0.80, 0.90);
            drawTextCentered(y2, "Move: A / D, arrow keys or mouse");
        }
        break;
    case LEVEL_CLEAR:
        if (mode === MODE_TUTORIAL)
        {
            drawTextCentered(y1, "TUTORIAL CLEAR!");
            drawTextCentered(y2, "Press N to go back");
        }
        else
        {
            drawTextCentered(y1, "STAGE CLEAR!  (" + (STAGES[stage].hitLimit - hitsLeft) + " hits)");
            drawTextCentered(y2, "ENTER: next stage   ESC: stage select");
        }
        break;
    case WIN:
        drawTextCentered(y1, "ALL STAGES CLEAR!");
        drawTextCentered(y2, "ENTER / ESC: stage select");
        break;
    case LOSE:
        if (mode === MODE_FREE)
        {
            drawTextCentered(y1, "GAME OVER   SCORE " + score + (newBest ? "   NEW BEST!" : ""));
            drawTextCentered(y2, "ENTER: retry   ESC: menu");
        }
        else
        {
            drawTextCentered(y1, outOfHits ? "OUT OF HITS!" : "GAME OVER");
            drawTextCentered(y2, "ENTER: retry   ESC: stage select");
        }
        break;
    }
}

// Called to draw scene
function renderScene()
{
    gl.clear(gl.COLOR_BUFFER_BIT);
    ctx.clearRect(0, 0, WORLD_W, WORLD_H);

    // draw background
    setColor(0.1, 0.12, 0.19);
    drawRect(WORLD_W / 2, WORLD_H / 2, WORLD_W, WORLD_H);

    switch (screen)
    {
    case SCR_MENU:         drawMenu();        break;
    case SCR_STAGE_SELECT: drawStageSelect(); break;
    case SCR_MODIFY:       drawModify();      break;
    case SCR_GAME:         drawGame();        break;
    case SCR_BYE:          drawBye();         break;
    }
}



// ===================== input =====================
let keyLeft = false, keyRight = false;

// letter keys, space, Enter, Escape (the old keyboard callback)
function keyboard(key)
{
    if (screen === SCR_BYE) { goScreen(SCR_MENU); return; }

    // ---- menus ----
    if (screen !== SCR_GAME)
    {
        switch (key)
        {
        case "Enter": case " ": activate(selectedBtn); break;
        case "w": moveSel(0, -1); break;
        case "s": moveSel(0, 1);  break;
        case "a": moveSel(-1, 0); break;
        case "d": moveSel(1, 0);  break;
        case "Escape": goScreen(SCR_MENU); break;
        }
        return;
    }

    // ---- in game ----
    switch (key)
    {
    case " ": case "Enter":
        if (state === READY) launchBall();  // start
        else if (state === LEVEL_CLEAR)
        {
            if (mode === MODE_TUTORIAL) goScreen(SCR_MENU);
            else startGame(MODE_STAGE, stage + 1);           // next stage
        }
        else if (state === WIN) leaveGame();
        else if (state === LOSE) startGame(mode, stage);     // retry
        break;
    case "a": keyLeft = true; break;
    case "d": keyRight = true; break;
    case "n":                                                // tutorial: back to menu
        if (mode === MODE_TUTORIAL) goScreen(SCR_MENU);
        break;
    case "Escape": leaveGame(); break;
    }
}

function keyboardUp(key)
{
    if (key === "a") keyLeft = false;
    if (key === "d") keyRight = false;
}

// arrow keys (the old special callback)
function special(key)
{
    if (screen === SCR_BYE) { goScreen(SCR_MENU); return; }
    if (screen !== SCR_GAME)
    {
        if (key === "ArrowUp")    moveSel(0, -1);
        if (key === "ArrowDown")  moveSel(0, 1);
        if (key === "ArrowLeft")  moveSel(-1, 0);
        if (key === "ArrowRight") moveSel(1, 0);
        return;
    }
    if (key === "ArrowLeft")  keyLeft = true;
    if (key === "ArrowRight") keyRight = true;
}

function specialUp(key)
{
    if (key === "ArrowLeft")  keyLeft = false;
    if (key === "ArrowRight") keyRight = false;
}

// window position -> world position
function mouseToWorld(e)
{
    const r = textCanvas.getBoundingClientRect();
    return {
        x: (e.clientX - r.left) * WORLD_W / r.width,
        y: (r.bottom - e.clientY) * WORLD_H / r.height    // window y goes down, world y goes up
    };
}

function mouseMove(wx, wy)
{
    if (screen === SCR_GAME)
    {
        paddle.x = wx;
        return;
    }
    const i = itemAt(wx, wy);          // menu: the button under the mouse lights up
    if (i >= 0 && i !== selectedBtn)
    {
        selectedBtn = i;
        playSfx(SFX_MENU_MOVE);
    }
}

function mouse(wx, wy)
{
    if (screen === SCR_BYE) { goScreen(SCR_MENU); return; }
    if (screen === SCR_GAME)
    {
        if (state === READY) launchBall();
        return;
    }
    const i = itemAt(wx, wy);
    if (i >= 0)
    {
        selectedBtn = i;
        activate(i);
    }
}

function initInput()
{
    window.addEventListener("keydown", function (e) {
        // don't let space / arrows scroll the page
        if (e.key === " " || e.key.startsWith("Arrow")) e.preventDefault();
        if (e.repeat) return;           // only count once if holding (glutIgnoreKeyRepeat)
        if (e.key.startsWith("Arrow")) special(e.key);
        else keyboard(e.key.length === 1 ? e.key.toLowerCase() : e.key);
    });
    window.addEventListener("keyup", function (e) {
        if (e.key.startsWith("Arrow")) specialUp(e.key);
        else keyboardUp(e.key.length === 1 ? e.key.toLowerCase() : e.key);
    });
    // switching to another window: let go of the keys
    window.addEventListener("blur", function () { keyLeft = keyRight = false; });

    textCanvas.addEventListener("mousemove", function (e) {
        const p = mouseToWorld(e);
        mouseMove(p.x, p.y);
    });
    textCanvas.addEventListener("mousedown", function (e) {
        if (e.button !== 0) return;     // left button only
        const p = mouseToWorld(e);
        mouse(p.x, p.y);
    });
}



// ===================== window size =====================
// CSS keeps the game 4:3; here the canvases get as many pixels as they show,
// so it stays sharp (the old ChangeSize + glViewport)
function resize()
{
    const r = glCanvas.getBoundingClientRect();
    const dpr = window.devicePixelRatio || 1;
    const w = Math.max(1, Math.round(r.width * dpr));
    const h = Math.max(1, Math.round(r.height * dpr));

    glCanvas.width = w;  glCanvas.height = h;
    textCanvas.width = w; textCanvas.height = h;
    gl.viewport(0, 0, w, h);

    // text: draw in world units (800 x 600), the canvas scales it
    ctx.setTransform(w / WORLD_W, 0, 0, h / WORLD_H, 0, 0);
}



// ===================== main =====================
let lastTime = 0;

// one frame: update then draw (the old TimerFunction)
function render()
{
    const now = performance.now();
    let dt = (now - lastTime) / 1000.0;
    lastTime = now;
    if (dt > 0.05) dt = 0.05;

    update(dt);
    renderScene();
    requestAnimFrame(render);
}

window.onload = function init()
{
    if (!initGL()) return;
    resize();
    window.addEventListener("resize", resize);
    initInput();
    initSfx();

    lastTime = performance.now();
    render();
};
