#include <array>
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <sidplayfp/sidplayfp.h>
#include <sidplayfp/SidTune.h>
#include <sidplayfp/SidTuneInfo.h>
#include <sidplayfp/SidInfo.h>
#include "builders/sidlite-builder/sidlite.h"

template <std::size_t N>
std::array<uint8_t, N> rom(const char *path) {
    std::array<uint8_t, N> data;
    std::ifstream in(path, std::ios::binary);
    if (!in.read(reinterpret_cast<char *>(data.data()), data.size())) {
        std::fprintf(stderr, "Cannot read ROM %s\n", path);
        std::exit(2);
    }
    return data;
}

int main(int argc, char **argv) {
    if (argc != 7) return 2;
    SidTune tune(argv[1]);
    if (!tune.getStatus()) {
        std::fprintf(stderr, "%s\n", tune.statusString());
        return 2;
    }
    tune.selectSong(1 + std::strtoul(argv[2], nullptr, 10));
    auto kernal = rom<8192>(argv[4]);
    auto basic = rom<8192>(argv[5]);
    auto chargen = rom<4096>(argv[6]);
    SIDLiteBuilder builder("SID2XEX probe");
    sidplayfp engine;
    auto config = engine.config();
    config.sidEmulation = &builder;
    config.powerOnDelay = 0;
    engine.setRoms(kernal.data(), basic.data(), chargen.data());
    if (!engine.config(config) || !engine.load(&tune)) {
        std::fprintf(stderr, "%s\n", engine.error());
        return 2;
    }
    if (engine.installedSIDs() != 1) return 2;
    std::fprintf(stderr, "timing %s, play $%04X\n", engine.info().speedString(), tune.getInfo()->playAddr());
    const unsigned int steps = std::strtoul(argv[3], nullptr, 10);
    for (unsigned int i = 0; i < steps; ++i) {
        if (engine.play(10000) < 0) {
            std::fprintf(stderr, "%s\n", engine.error());
            return 2;
        }
    }
}
