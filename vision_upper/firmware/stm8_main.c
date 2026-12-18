/* ============================================================================
 * 协议最小固件 —— 上位机联调用的第一版
 *
 * 目标：把"字节对不对"跑通。所有动作（MOV / CYL / START）都是桩，
 *       立刻回 ACK + 立刻报完成，没有任何真实运动。接上机构以后只改标了
 *       TODO 的那几处，协议部分一个字都不用动。
 *
 * 环境：STM8S208MBT6B + STM8S 标准外设库（SPL）
 *       时钟 HSI 16 MHz（SPL 复位后默认只有 2 MHz，必须自己抬到 16 MHz）
 *
 * 依赖：**只依赖 stm8s.h，不包含 string.h / stdio.h**，
 *       字符串操作全部手写（见下面的 slen / scat / streq / scopy）。
 *
 * 已实现：HELLO / PING / STATUS? / HOME / MOV / JOG / CYL / ORDER / START / RESET
 *         异或校验、ACK 回显序号、未回零拒绝动作（E07）、未知指令（E06）
 * ==========================================================================*/

#include "stm8s.h"

#define LINE_MAX   64
#define RXSIZE     64           /* 必须是 2 的幂 */
#define BAUDRATE   115200

/* ---- 接收环形缓冲（中断写、主循环读） ---- */
static volatile uint8_t rxbuf[RXSIZE];
static volatile uint8_t rxhead = 0;
static volatile uint8_t rxtail = 0;

/* ---- 行缓冲与状态 ---- */
static char     line[LINE_MAX];
static uint8_t  linelen = 0;

static uint16_t evt_seq = 0;
static uint16_t sts_seq = 0;    /* STS 是应答，序号独立，否则上位机会报事件丢帧 */
static uint8_t  homed   = 0;
static uint8_t  busy    = 0;
static uint16_t pos     = 0;    /* 0.1 mm */
static uint8_t  fault   = 0;

/* ======================= 手写的字符串工具（替代 string.h）============== */

static uint8_t slen(const char *s)
{
    uint8_t n = 0;
    while (s[n]) n++;
    return n;
}

static void scat(char *dst, const char *src)
{
    while (*dst) dst++;             /* 走到末尾 */
    while (*src) *dst++ = *src++;
    *dst = '\0';
}

static void scopy(char *dst, const char *src)
{
    while (*src) *dst++ = *src++;
    *dst = '\0';
}

/* 相等返回 1 */
static uint8_t streq(const char *a, const char *b)
{
    while (*a && *a == *b) { a++; b++; }
    return (uint8_t)(*a == *b);
}

/* ============================ 发送 ====================================== */

static void uart_putc(char c)
{
    while (!(UART1->SR & UART1_SR_TXE)) { }
    UART1->DR = (uint8_t)c;
}

static void uart_puts(const char *s)
{
    while (*s) uart_putc(*s++);
}

static uint8_t xor_sum(const char *s, uint8_t n)
{
    uint8_t v = 0;
    while (n--) v ^= (uint8_t)*s++;
    return v;
}

/* 把 body 发出去，自动补 "*XX\n" */
static void send_body(const char *body)
{
    static const char HEX[] = "0123456789ABCDEF";
    uint8_t chk = xor_sum(body, slen(body));
    uart_puts(body);
    uart_putc('*');
    uart_putc(HEX[(chk >> 4) & 0x0F]);
    uart_putc(HEX[chk & 0x0F]);
    uart_putc('\n');
}

/* 拼 "KIND,###" */
static void build_head(char *dst, const char *kind, uint16_t seq)
{
    uint8_t i = 0;
    while (*kind) dst[i++] = *kind++;
    dst[i++] = ',';
    dst[i++] = (char)('0' + (seq / 100) % 10);
    dst[i++] = (char)('0' + (seq / 10) % 10);
    dst[i++] = (char)('0' + seq % 10);
    dst[i] = '\0';
}

/* 往 dst 末尾追加一个无符号数（不依赖 sprintf） */
static void cat_u16(char *dst, uint16_t v)
{
    char tmp[6];
    char one[2];
    uint8_t i = 0, j;
    if (v == 0) { scat(dst, "0"); return; }
    while (v) { tmp[i++] = (char)('0' + v % 10); v /= 10; }
    one[1] = '\0';
    for (j = 0; j < i; j++) { one[0] = tmp[i - 1 - j]; scat(dst, one); }
}

static void do_ack(uint16_t seq)
{
    char b[16];
    build_head(b, "ACK", seq);
    send_body(b);
}

static void do_nak(uint16_t seq, const char *reason)
{
    char b[32];
    build_head(b, "NAK", seq);
    scat(b, ",");
    scat(b, reason);
    send_body(b);
}

static void do_evt(const char *op, const char *args)
{
    char b[48];
    build_head(b, "EVT", evt_seq);
    evt_seq = (uint16_t)((evt_seq + 1) % 1000);
    scat(b, ",");
    scat(b, op);
    if (args && *args) {
        scat(b, ",");
        scat(b, args);
    }
    send_body(b);
}

static void do_sts(void)
{
    char b[48];
    build_head(b, "STS", sts_seq);
    sts_seq = (uint16_t)((sts_seq + 1) % 1000);
    scat(b, busy ? ",RUN" : ",IDLE");
    scat(b, ",");
    cat_u16(b, pos);
    scat(b, homed ? ",1" : ",0");
    scat(b, fault ? ",1" : ",0");       /* TODO: 换成真实故障码 */
    send_body(b);
}

/* ============================ 解析 ====================================== */

/* 按 ',' 切一刀：返回当前字段，推进 *pp */
static char *cut(char **pp)
{
    char *cur = *pp;
    char *p;
    if (cur == 0) return 0;
    p = cur;
    while (*p && *p != ',') p++;
    if (*p == ',') { *p = '\0'; *pp = p + 1; }
    else { *pp = 0; }
    return cur;
}

static uint8_t hex2(const char *p)
{
    uint8_t h = 0, i;
    for (i = 0; i < 2; i++) {
        char c = p[i];
        h <<= 4;
        if (c >= '0' && c <= '9')      h |= (uint8_t)(c - '0');
        else if (c >= 'A' && c <= 'F') h |= (uint8_t)(c - 'A' + 10);
        else if (c >= 'a' && c <= 'f') h |= (uint8_t)(c - 'a' + 10);
    }
    return h;
}

/* 不限制位数：MOV,1200 是 4 位，必须能解析 */
static uint16_t parse_u16(const char *s)
{
    uint16_t v = 0;
    while (*s >= '0' && *s <= '9') {
        v = (uint16_t)(v * 10 + (uint16_t)(*s - '0'));
        s++;
    }
    return v;
}

static void handle_line(char *s)
{
    char *star = 0;
    char *cur = s;
    char *type, *seqs, *op;
    uint16_t seq;
    uint16_t i;

    /* 找校验位（先算再截断，异或要覆盖 '*' 之前的部分） */
    for (i = 0; s[i]; i++) {
        if (s[i] == '*') { star = &s[i]; break; }
    }
    if (star) {
        if (!star[1] || !star[2]) {     /* "*" 后面不足两位，别越界读 */
            do_nak(0, "CRC");
            return;
        }
        uint8_t want = hex2(star + 1);
        uint8_t got  = xor_sum(s, (uint8_t)(star - s));
        *star = '\0';
        if (want != got) {
            do_nak(0, "CRC");       /* 校验坏了，序号可能也坏了，用 000 */
            return;
        }
    }
    /* 没有 '*' 的帧照收，方便串口助手手敲（协议允许调试模式） */

    type = cut(&cur);
    seqs = cut(&cur);
    op   = cut(&cur);
    if (!type || !seqs || !op) return;
    if (!streq(type, "CMD")) return;

    seq = parse_u16(seqs);

    /* ---- 未回零：动作类一律拒绝（协议 R5） ---- */
    if (!homed &&
        (streq(op, "MOV") || streq(op, "CYL") ||
         streq(op, "JOG") || streq(op, "START"))) {
        do_nak(seq, "E07");
        return;
    }

    /* ---- 忙时拒绝新的运动指令（协议 R4） ---- */
    if (busy &&
        (streq(op, "MOV") || streq(op, "CYL") || streq(op, "START"))) {
        do_nak(seq, "BUSY");
        return;
    }

    /* ---- 分派 ---- */
    if (streq(op, "HELLO")) {
        do_ack(seq);
        homed = 0;                      /* 重新握手 = 回到未知位置 */
        do_evt("READY", "");
    }
    else if (streq(op, "PING")) {
        do_ack(seq);
    }
    else if (streq(op, "STATUS?")) {
        do_ack(seq);
        do_sts();
    }
    else if (streq(op, "RESET")) {
        busy = 0; fault = 0; homed = 0;
        do_ack(seq);
    }
    else if (streq(op, "HOME")) {
        do_ack(seq);
        /* TODO: 真正回零 —— 反向慢速碰 ZERO 开关，然后清零位置计数器 */
        pos = 0;
        homed = 1;
        do_evt("HOME_DONE", "");
    }
    else if (streq(op, "MOV")) {
        char *target = cut(&cur);
        do_ack(seq);
        /* TODO: 真正移动，到达后发 MOV_DONE */
        if (target) {
            pos = parse_u16(target);
            do_evt("MOV_DONE", target);
        }
    }
    else if (streq(op, "JOG")) {
        char *dir  = cut(&cur);
        char *dist = cut(&cur);
        do_ack(seq);
        if (dir && dist) {
            uint16_t d = parse_u16(dist);
            pos = (dir[0] == '-') ? (uint16_t)(pos - d) : (uint16_t)(pos + d);
        }
        do_evt("MOV_DONE", "");
    }
    else if (streq(op, "CYL")) {
        char *name  = cut(&cur);
        char *where = cut(&cur);
        do_ack(seq);
        /* TODO: 驱动电磁阀，等传感器到位后再报 CYL_DONE */
        if (name && where) {
            char args[24];
            scopy(args, name);
            scat(args, ",");
            scat(args, where);
            do_evt("CYL_DONE", args);
            if (streq(name, "ROT") && where[0] == '1')
                do_evt("SENSOR", "TRAY_BLACK,1");
            if (streq(name, "FLIP") && where[0] == '1')
                do_evt("SENSOR", "FLIP_LEVEL,1");
        }
    }
    else if (streq(op, "ORDER")) {
        do_ack(seq);                    /* 桩：只回 ACK，订单先不存 */
    }
    else if (streq(op, "START")) {
        do_ack(seq);
        /* TODO: 换成真正的顺序控制（位置2 停 10 s、翻转、冲压保压 3 s…）
           这里把事件一次性全吐出来，只为让上位机的界面和日志跑通 */
        do_evt("CYL_DONE", "ROT,1");
        do_evt("SENSOR", "TRAY_BLACK,1");
        do_evt("MOV_DONE", "1200");
        do_evt("WAIT", "10000");
        do_evt("CYL_DONE", "FLIP,1");
        do_evt("SENSOR", "FLIP_LEVEL,1");
        do_evt("CYL_DONE", "PUNCH,1");
        pos = 0;
        do_evt("CYCLE_DONE", "");
    }
    else {
        do_nak(seq, "E06");
    }
}

/* ============================ 初始化 ==================================== */

static void uart1_init(void)
{
    UART1_DeInit();
    /* 波特率必须强转 u32：STM8 的 int 只有 16 位，115200 会溢出 */
    UART1_Init((u32)BAUDRATE,
               UART1_WORDLENGTH_8D,
               UART1_STOPBITS_1,
               UART1_PARITY_NO,
               UART1_SYNCMODE_CLOCK_DISABLE,
               UART1_MODE_TXRX_ENABLE);
    UART1_ITConfig(UART1_IT_RXNE_OR, ENABLE);
    UART1_Cmd(ENABLE);
}

int main(void)
{
    /* HSI 16 MHz。SPL 复位后默认 2 MHz，不抬频波特率会差 8 倍 */
    CLK_HSIPrescalerConfig(CLK_PRESCALER_HSIDIV1);

    /* UART1: TX = PD5, RX = PD4。以你板子原理图为准，接错就完全没回音 */
    GPIO_Init(GPIOD, GPIO_PIN_5, GPIO_MODE_OUT_PP_HIGH_FAST);
    GPIO_Init(GPIOD, GPIO_PIN_4, GPIO_MODE_IN_PU_NO_IT);

    uart1_init();
    enableInterrupts();

    do_evt("READY", "");                /* 上电先喊一声，--raw 就能看见回音 */

    while (1) {
        while (rxhead != rxtail) {
            char c = (char)rxbuf[rxtail];
            rxtail = (uint8_t)((rxtail + 1) & (RXSIZE - 1));

            if (c == '\r') continue;
            if (c == '\n') {
                line[linelen] = '\0';
                if (linelen) handle_line(line);
                linelen = 0;
            }
            else if (linelen < LINE_MAX - 1) {
                line[linelen++] = c;
            }
            else {
                linelen = 0;            /* 溢出，丢整帧 */
            }
        }
    }
}

/* ============================================================================
 * 接收中断
 *
 * 用 STVD + SPL 建工程时，stm8s_it.c 里已经有一个空壳
 * UART1_RX_IRQHandler（编号可能不是 21）。**把下面花括号里的内容搬进去**，
 * 不要另写一个带 INTERRUPT_HANDLER 的函数，否则会多重定义。
 * 只有你自己新建工程、没有 it 文件时，才用下面这整个函数。
 * ==========================================================================*/
#ifdef __IAR_SYSTEMS_ICC__
#pragma vector = 21
__interrupt void UART1_RX_IRQHandler(void)
#else
INTERRUPT_HANDLER(UART1_RX_IRQHandler, 21)
#endif
{
    uint8_t d = UART1->DR;              /* 读 DR 自动清 RXNE */
    uint8_t next = (uint8_t)((rxhead + 1) & (RXSIZE - 1));
    if (next != rxtail) {               /* 缓冲满就丢新的，绝不在中断里等待 */
        rxbuf[rxhead] = d;
        rxhead = next;
    }
}
