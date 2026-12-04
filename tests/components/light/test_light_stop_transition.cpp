#include <gtest/gtest.h>

#include <array>

#include "esphome/components/light/addressable_light.h"
#include "esphome/components/light/light_effect.h"
#include "esphome/components/light/light_output.h"
#include "esphome/components/light/light_state.h"
#include "esphome/components/light/transformers.h"

namespace esphome::light::testing {

namespace {

// A fade whose clock a test can move forward, so its progress does not depend on how fast the test runs
class SteppedTransition : public LightTransitionTransformer {
 public:
  void advance(uint32_t ms) { this->start_time_ -= ms; }
};

class SteppedOutput : public LightOutput {
 public:
  explicit SteppedOutput(std::initializer_list<ColorMode> modes) { this->modes_.set_supported_color_modes(modes); }
  LightTraits get_traits() override {
    LightTraits traits = this->modes_;
    traits.set_min_mireds(153.0f);
    traits.set_max_mireds(500.0f);
    return traits;
  }
  std::unique_ptr<LightTransformer> create_default_transition() override {
    auto transition = make_unique<SteppedTransition>();
    this->last_transition = transition.get();
    return transition;
  }
  void write_state(LightState *state) override { this->writes++; }
  // The newest fade; only valid while it runs
  SteppedTransition *last_transition{nullptr};
  int writes{0};

 protected:
  LightTraits modes_;
};

class SteppedAddressableTransition : public AddressableLightTransformer {
 public:
  using AddressableLightTransformer::AddressableLightTransformer;
  void advance(uint32_t ms) { this->start_time_ -= ms; }
};

// Four RGBW pixels in memory, faded by the addressable transition, which writes the pixels and not the light's values
class SteppedStrip : public AddressableLight {
 public:
  SteppedStrip()
      : accessor_impl_(this->buffer_.data(), this->buffer_.data() + PIXELS * 4, ChannelColors{0, 1, 2, 3},
                       &this->correction_) {
    this->accessor_ = &this->accessor_impl_;
  }
  int32_t size() const override { return PIXELS; }
  void clear_effect_data() override {}
  LightTraits get_traits() override {
    LightTraits traits;
    traits.set_supported_color_modes({ColorMode::RGB});
    return traits;
  }
  void write_state(LightState *state) override {}
  std::unique_ptr<LightTransformer> create_default_transition() override {
    auto transition = make_unique<SteppedAddressableTransition>(*this);
    this->last_transition = transition.get();
    return transition;
  }
  SteppedAddressableTransition *last_transition{nullptr};

 protected:
  static constexpr int32_t PIXELS = 4;
  std::array<uint8_t, PIXELS * 5> buffer_{};
  CorrectedBufferColorAccessor accessor_impl_;
};

class NoopEffect : public LightEffect {
 public:
  using LightEffect::LightEffect;
  void apply() override {}
};

class Listener : public LightRemoteValuesListener, public LightTargetStateReachedListener {
 public:
  explicit Listener(LightState *state) : state_(state) {
    state->add_remote_values_listener(static_cast<LightRemoteValuesListener *>(this));
    state->add_target_state_reached_listener(static_cast<LightTargetStateReachedListener *>(this));
  }
  void on_light_remote_values_update() override { this->published++; }
  // Counted the way the on_turn_off trigger checks it
  void on_light_target_state_reached() override {
    this->reached++;
    this->reached_off += !this->state_->current_values.is_on();
  }
  int published{0};
  int reached{0};
  int reached_off{0};

 protected:
  LightState *state_;
};

class LightStopTransitionTest : public ::testing::Test {
 protected:
  explicit LightStopTransitionTest(std::initializer_list<ColorMode> modes = {ColorMode::BRIGHTNESS})
      : output_(modes), state_(&this->output_), listener_(&this->state_) {}

  void SetUp() override { this->state_.loop(); }  // the initial write of a fresh state

  void set_now_(float brightness) {
    this->state_.turn_on().set_brightness(brightness).set_transition_length(0).perform();
    this->state_.loop();
  }

  /// Move the newest fade forward by `ms` and apply it.
  void advance_(uint32_t ms) {
    this->output_.last_transition->advance(ms);
    this->state_.loop();
  }

  SteppedOutput output_;
  LightState state_;
  Listener listener_;
};

class LightStopTransitionColorModeTest : public LightStopTransitionTest {
 protected:
  LightStopTransitionColorModeTest() : LightStopTransitionTest({ColorMode::RGB, ColorMode::COLOR_TEMPERATURE}) {}
};

}  // namespace

TEST_F(LightStopTransitionTest, DoesNothingWhenIdle) {
  this->set_now_(0.5f);
  const LightColorValues before = this->state_.remote_values;
  const int published = this->listener_.published;
  const int writes = this->output_.writes;

  EXPECT_FALSE(this->state_.stop_transition());
  this->state_.loop();

  EXPECT_EQ(this->state_.remote_values, before);
  EXPECT_EQ(this->state_.current_values, before);
  EXPECT_EQ(this->listener_.published, published);
  EXPECT_EQ(this->output_.writes, writes);
}

TEST_F(LightStopTransitionTest, KeepsTheBrightnessReached) {
  this->set_now_(0.2f);
  this->state_.turn_on().set_brightness(1.0f).set_transition_length(1000).perform();
  this->advance_(500);
  const float reached = this->state_.current_values.get_brightness();
  ASSERT_GT(reached, 0.2f);
  ASSERT_LT(reached, 1.0f);
  const int published = this->listener_.published;
  const int reached_calls = this->listener_.reached;
  const int writes = this->output_.writes;

  EXPECT_TRUE(this->state_.stop_transition());

  EXPECT_FALSE(this->state_.is_transitioning());
  EXPECT_FLOAT_EQ(this->state_.remote_values.get_brightness(), reached);
  EXPECT_EQ(this->state_.current_values, this->state_.remote_values);
  EXPECT_EQ(this->state_.get_reported_values(), this->state_.remote_values);
  EXPECT_EQ(this->listener_.published, published + 1);
  EXPECT_EQ(this->listener_.reached, reached_calls + 1);
  this->state_.loop();
  EXPECT_EQ(this->output_.writes, writes + 1);
  // Nothing moves afterwards, and a second stop has nothing left to stop
  this->state_.loop();
  EXPECT_FLOAT_EQ(this->state_.current_values.get_brightness(), reached);
  EXPECT_FALSE(this->state_.stop_transition());
  EXPECT_EQ(this->listener_.published, published + 1);
}

TEST_F(LightStopTransitionTest, AFadeOffStaysOn) {
  this->set_now_(0.8f);
  this->state_.turn_off().set_transition_length(1000).perform();
  ASSERT_FALSE(this->state_.remote_values.is_on());
  this->advance_(500);

  EXPECT_TRUE(this->state_.stop_transition());

  EXPECT_TRUE(this->state_.remote_values.is_on());
  EXPECT_TRUE(this->state_.current_values.is_on());
  EXPECT_GT(this->state_.remote_values.get_brightness(), 0.0f);
  EXPECT_LT(this->state_.remote_values.get_brightness(), 0.8f);
  EXPECT_EQ(this->listener_.reached_off, 0);
}

TEST_F(LightStopTransitionTest, ANewTransitionStartsFromTheStop) {
  this->set_now_(0.1f);
  this->state_.turn_on().set_brightness(0.9f).set_transition_length(1000).perform();
  this->advance_(500);
  ASSERT_TRUE(this->state_.stop_transition());
  const float stopped = this->state_.remote_values.get_brightness();

  this->state_.turn_on().set_brightness(0.1f).set_transition_length(1000).perform();
  EXPECT_TRUE(this->state_.is_transitioning());
  EXPECT_FLOAT_EQ(this->state_.remote_values.get_brightness(), 0.1f);
  this->advance_(1);
  EXPECT_NEAR(this->state_.current_values.get_brightness(), stopped, 0.01f);
  this->advance_(1000);
  EXPECT_FALSE(this->state_.is_transitioning());
  EXPECT_FLOAT_EQ(this->state_.current_values.get_brightness(), 0.1f);
}

TEST_F(LightStopTransitionTest, EndsAFlashAtTheValuesFromBeforeIt) {
  this->set_now_(0.4f);
  this->state_.turn_on().set_brightness(1.0f).set_flash_length(1000).perform();
  this->state_.loop();
  ASSERT_TRUE(this->state_.is_transitioning());

  EXPECT_TRUE(this->state_.stop_transition());

  EXPECT_FALSE(this->state_.is_transitioning());
  EXPECT_FLOAT_EQ(this->state_.remote_values.get_brightness(), 0.4f);
  EXPECT_FLOAT_EQ(this->state_.current_values.get_brightness(), 0.4f);
}

TEST_F(LightStopTransitionTest, LeavesAnEffectAlone) {
  NoopEffect effect("Noop");
  LightEffect *effects[] = {&effect};
  this->state_.add_effects(effects, 1);
  this->set_now_(0.5f);
  this->state_.turn_on().set_effect("Noop").perform();
  this->state_.turn_on().set_brightness(1.0f).set_transition_length(1000).perform();
  ASSERT_EQ(this->state_.get_current_effect_index(), 1u);
  ASSERT_TRUE(this->state_.is_transitioning());

  EXPECT_FALSE(this->state_.stop_transition());

  EXPECT_TRUE(this->state_.is_transitioning());
  EXPECT_EQ(this->state_.get_current_effect_index(), 1u);
}

TEST_F(LightStopTransitionColorModeTest, StaysOnInTheMiddleOfAColorModeChange) {
  this->state_.turn_on()
      .set_color_mode(ColorMode::RGB)
      .set_brightness(0.8f)
      .set_rgb(1.0f, 0.0f, 0.0f)
      .set_transition_length(0)
      .perform();
  this->state_.loop();
  this->state_.turn_on().set_color_temperature(300.0f).set_transition_length(1000).perform();
  // A quarter in, the old mode is half way to dark
  this->advance_(250);
  ASSERT_GT(this->state_.current_values.get_state(), 0.0f);
  ASSERT_LT(this->state_.current_values.get_state(), 1.0f);

  EXPECT_TRUE(this->state_.stop_transition());

  EXPECT_FLOAT_EQ(this->state_.remote_values.get_state(), 1.0f);
  EXPECT_EQ(this->state_.remote_values.get_color_mode(), ColorMode::RGB);
  EXPECT_GT(this->state_.remote_values.get_brightness(), 0.0f);
  EXPECT_LT(this->state_.remote_values.get_brightness(), 0.8f);
}

TEST(LightStopTransitionAddressable, KeepsTheLevelThePixelsReached) {
  SteppedStrip strip;
  LightState state(&strip);
  strip.setup_state(&state);
  state.turn_on().set_brightness(0.2f).set_rgb(1.0f, 0.0f, 0.0f).set_transition_length(0).perform();
  state.loop();
  const uint8_t start_red = strip[0].get_raw().red;
  state.turn_on().set_brightness(1.0f).set_transition_length(1000).perform();
  state.loop();  // the first step reads the starting pixels
  strip.last_transition->advance(500);
  state.loop();
  const uint8_t reached_red = strip[0].get_raw().red;
  ASSERT_GT(reached_red, start_red);
  ASSERT_LT(reached_red, 255);

  EXPECT_TRUE(state.stop_transition());

  EXPECT_FALSE(state.is_transitioning());
  EXPECT_EQ(state.remote_values, state.current_values);
  EXPECT_GT(state.remote_values.get_brightness(), 0.2f);
  EXPECT_LT(state.remote_values.get_brightness(), 1.0f);
  state.loop();
  // The pixels drawn from the stopped values match where the fade left them
  EXPECT_NEAR(strip[0].get_raw().red, reached_red, 2);
}

TEST(LightStopTransitionAddressable, AFadeOffStaysOn) {
  SteppedStrip strip;
  LightState state(&strip);
  strip.setup_state(&state);
  state.turn_on().set_brightness(0.8f).set_rgb(0.0f, 1.0f, 0.0f).set_transition_length(0).perform();
  state.loop();
  state.turn_off().set_transition_length(1000).perform();
  state.loop();
  strip.last_transition->advance(500);
  state.loop();
  const uint8_t reached_green = strip[0].get_raw().green;

  EXPECT_TRUE(state.stop_transition());

  EXPECT_TRUE(state.remote_values.is_on());
  EXPECT_GT(state.remote_values.get_brightness(), 0.0f);
  EXPECT_LT(state.remote_values.get_brightness(), 0.8f);
  state.loop();
  EXPECT_NEAR(strip[0].get_raw().green, reached_green, 2);
}

#ifdef USE_LIGHT_TRANSITION_PUBLISH_INTERVAL
TEST_F(LightStopTransitionTest, ReportsTheStopOnceWithAPublishInterval) {
  this->state_.set_transition_state_publish_interval(100);
  this->set_now_(0.2f);
  this->state_.turn_on().set_brightness(1.0f).set_transition_length(1000).perform();
  // During the fade the target is the remote value and the samples are reported
  EXPECT_FLOAT_EQ(this->state_.remote_values.get_brightness(), 1.0f);
  this->advance_(500);
  EXPECT_EQ(&this->state_.get_reported_values(), &this->state_.current_values);
  const int published = this->listener_.published;

  EXPECT_TRUE(this->state_.stop_transition());

  EXPECT_EQ(&this->state_.get_reported_values(), &this->state_.remote_values);
  EXPECT_EQ(this->state_.remote_values, this->state_.current_values);
  EXPECT_LT(this->state_.remote_values.get_brightness(), 1.0f);
  EXPECT_EQ(this->listener_.published, published + 1);
  this->state_.loop();
  EXPECT_EQ(this->listener_.published, published + 1);
}

TEST_F(LightStopTransitionTest, ReportsAStoppedFlashOnceWithAPublishInterval) {
  this->state_.set_transition_state_publish_interval(100);
  this->set_now_(0.4f);
  this->state_.turn_on().set_brightness(1.0f).set_flash_length(1000).perform();
  this->state_.loop();
  const int published = this->listener_.published;

  EXPECT_TRUE(this->state_.stop_transition());

  EXPECT_FLOAT_EQ(this->state_.get_reported_values().get_brightness(), 0.4f);
  EXPECT_EQ(this->listener_.published, published + 1);
}
#endif  // USE_LIGHT_TRANSITION_PUBLISH_INTERVAL

}  // namespace esphome::light::testing
