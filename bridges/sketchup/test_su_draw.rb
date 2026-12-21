# frozen_string_literal: true

require_relative 'su_draw'

module Geom
  Point3d = Struct.new(:x, :y, :z)
  Vector3d = Struct.new(:x, :y, :z)

  class Transformation
    attr_reader :operations

    def initialize(operations = [])
      @operations = operations
    end

    def self.translation(offset) = new([[:translation, offset]])
    def self.rotation(center, axis, angle) = new([[:rotation, center, axis, angle]])
    def self.scaling(*args) = new([[:scaling, *args]])

    def *(right) = self.class.new(@operations + right.operations)
    def to_a = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]
  end
end

module Sketchup
  Color = Struct.new(:red, :green, :blue)
end

class TestEdge
  Vertex = Struct.new(:position)

  attr_accessor :soft, :smooth, :hidden
  attr_reader :start, :end

  def initialize(first = Geom::Point3d.new(0, 0, 0), last = Geom::Point3d.new(1, 0, 0))
    @start = Vertex.new(first)
    @end = Vertex.new(last)
  end
end

class TestFace
  attr_reader :boundary, :edges, :extrusion, :reversed
  attr_accessor :material, :back_material

  def initialize(boundary)
    @boundary = boundary
    @edges = boundary[0].is_a?(TestEdge) ? boundary : boundary.length.times.map { TestEdge.new }
  end

  def pushpull(distance, copy) = @extrusion = [distance, copy]
  def reverse! = @reversed = true
end

class TestGroup
  attr_accessor :name, :material, :transformation
  attr_reader :entities

  def initialize
    @entities = TestEntities.new
    @transformation = Geom::Transformation.new
  end

  def transform!(transform) = @transformation = transform * @transformation
end

class TestEntities
  attr_reader :groups, :faces, :circles, :arcs, :lines, :curves
  attr_accessor :invalid_face

  def initialize
    @groups = []
    @faces = []
    @circles = []
    @arcs = []
    @lines = []
    @curves = []
  end

  def add_group
    group = TestGroup.new
    @groups << group
    group
  end

  def add_face(boundary)
    return nil if @invalid_face

    face = TestFace.new(boundary)
    @faces << face
    face
  end

  def add_line(first, last)
    edge = TestEdge.new(first, last)
    @lines << edge
    edge
  end

  def add_edges(points) = points.each_cons(2).map { |a, b| add_line(a, b) }

  def add_curve(points)
    @curves << points
    add_edges(points)
  end

  def add_circle(center, normal, radius, segments)
    @circles << [center, normal, radius, segments]
    segments.times.map { TestEdge.new }
  end

  def add_arc(center, xaxis, normal, radius, start_angle, end_angle, segments)
    @arcs << [center, xaxis, normal, radius, start_angle, end_angle, segments]
    segments.times.map { TestEdge.new }
  end
end

def assert_equal(expected, actual)
  raise "expected #{expected.inspect}, got #{actual.inspect}" unless expected == actual
end

def assert_error(script, expected, entities = TestEntities.new)
  JGSketchUp::Drawing.run(entities, script)
  raise "expected a drawing error for #{script.inspect}"
rescue JGSketchUp::Drawing::Error => e
  raise "expected #{expected.inspect}, got #{e.message.inspect}" unless expected.match?(e.message)
end

entities = TestEntities.new
output = JGSketchUp::Drawing.run(entities, <<~'RUBY')
  def add_pedestal(target, width, thickness)
    f = target.add_face(ORIGIN, point(width, 0, 0), point(width, width, 0), [0, width, 0])
    f.reverse!
    f.material = rgb(187, 172, 146)
    f.back_material = rgb(135, 127, 111)
    f.pushpull(thickness, true)
    return f
  end

  width = 50.8.mm
  3.times do |i|
    group = entities.add_group
    group.name = "台座 #{i + 1}"
    group.transform!(translation([i * width, 0, 0]) * rotation(ORIGIN, Z_AXIS, 90.degrees))
    f = add_pedestal(group.entities, width, cm(2.54))
    f.edges.each { |edge| edge.soft = true }
  end
  puts '完成 3 个台座'
RUBY
assert_equal("完成 3 个台座\n", output)
assert_equal(3, entities.groups.length)
assert_equal(0, entities.faces.length)
group = entities.groups.last
assert_equal('台座 3', group.name)
assert_equal([[:translation, Geom::Vector3d.new(4.0, 0, 0)],
              [:rotation, Geom::Point3d.new(0, 0, 0), Geom::Vector3d.new(0, 0, 1), Math::PI / 2]],
             group.transformation.operations)
face = group.entities.faces.first
assert_equal(Geom::Point3d.new(2.0, 2.0, 0), face.boundary[2])
assert_equal([1.0, true], face.extrusion)
assert_equal(true, face.reversed)
assert_equal(Sketchup::Color.new(187, 172, 146), face.material)
assert_equal(Sketchup::Color.new(135, 127, 111), face.back_material)
assert_equal([true] * 4, face.edges.map(&:soft))

entities = TestEntities.new
output = JGSketchUp::Drawing.run(entities, <<~'RUBY')
  group = entities.add_group
  edges = group.entities.add_circle([0, 0, 0], Z_AXIS, 2, 32)
  face = group.entities.add_face(edges)
  face.pushpull(3)
  group.entities.add_arc(ORIGIN, X_AXIS, Z_AXIS, 4, 0, Math::PI, 8)
  group.entities.add_curve([[0, 0, 0], [4, 0, 0], [4, 4, 0]])
  edge = group.entities.add_line([0, 0, 1], [0, 0, 2])
  edge.smooth = true
  edge.hidden = false
  puts edge.end_point.z
RUBY
assert_equal("2.0\n", output)
geometry = entities.groups.first.entities
assert_equal([Geom::Point3d.new(0, 0, 0), Geom::Vector3d.new(0, 0, 1), 2, 32], geometry.circles.first)
assert_equal([4, 0, Math::PI, 8], geometry.arcs.first.drop(3))
assert_equal(32, geometry.faces.first.boundary.length)
assert_equal([3, false], geometry.faces.first.extrusion)
assert_equal(true, geometry.lines.last.smooth)
assert_equal(false, geometry.lines.last.hidden)

output = JGSketchUp::Drawing.run(TestEntities.new, <<~'RUBY')
  sum = 0
  positions = (1...5).map { |i| i ** 2 }
  positions.each_with_index do |position, index|
    next if index == 0
    break if index == 3
    sum += position
  end
  count = 0
  until count >= 3
    count += 1
  end
  count -= 1 while count > 1
  if false && missing_call
    puts 'skip'
  elsif true || missing_call
    puts sum, count, positions[-1], Math.sqrt(9), sin(90.degrees).round
  end
RUBY
assert_equal("13\n1\n16\n3.0\n1\n", output)

[
  ['entities.model', /line 1: unsupported entities method model/],
  ['entities.add_group.instance_eval', /line 1: unsupported group method instance_eval/],
  ['File', /line 1: unknown constant/],
  ['::Kernel', /line 1: unsupported Ruby syntax/],
  ['Object::File', /line 1: unknown constant/],
  ['require "other"', /line 1: unknown drawing function/],
  ['`other`', /line 1: unsupported Ruby syntax xstring_literal/],
  ['nil.puts(1)', /line 1: unsupported method puts/],
  ['$hidden = 1', /line 1: only local variables/],
  ['@hidden', /line 1: only local variables/],
  ['def entities.test; end', /line 1: unsupported Ruby syntax defs/],
  ['BEGIN { puts 1 }', /line 1: unsupported Ruby syntax BEGIN/],
  ['1 ** 100000', /line 1: exponent/],
  ['1e999', /line 1: expected a finite number/],
  ['(1..50000).each { |i| puts i }', /line 1: loop exceeds/],
  ['(1..4097).map { |i| i }', /line 1: array exceeds/],
  ['entities.add_circle(ORIGIN, Z_AXIS, 1, 900)', /line 1: segments/],
  ['entities.add_line([0, 0, 0], [999999999, 0, 0])', /line 1: dimension exceeds/],
  ['groups = entities; 30.times { groups = groups.add_group.entities }', /line 1: group nesting/],
  ["outer = entities.add_circle(ORIGIN, Z_AXIS, 1)\nentities.add_group.entities.add_face(outer)", /line 2: face edges must belong to the same drawing group/],
  ["puts 'hi'\nno_such_function()", /line 2: unknown drawing function/],
  ["puts 'hi'\n  argument(1,)", /line 2: unknown drawing function/],
  ["puts 1\nend", /line 2: syntax error/],
  ['a = []; a << a; puts a[0].class', /line 1: unsupported array method class/],
  ['f = 1; puts(*[f])', /line 1: arguments must be explicit/],
  ['def again; again; end; again', /line 1: expression or call nesting/],
  ['1000.times { 1000.times { 1 } }', /line 1: step limit/],
  ['break', /line 1: break used outside its body/],
  ['def misplaced; break; end; 1.times { misplaced }', /line 1: break or next cannot leave a function body/],
  [' ' * 180_001, /line 1: code must contain/]
].each { |script, expected| assert_error(script, expected) }

entities = TestEntities.new
entities.invalid_face = true
assert_error("puts 'start'\nentities.add_face(ORIGIN, [1, 0, 0], [1, 1, 0])",
             /line 2: SketchUp could not create the face/, entities)

output = JGSketchUp::Drawing.run(TestEntities.new, '100.times { puts "' + ('极光' * 100) + '" }')
assert_equal(true, output.valid_encoding?)
assert_equal(true, output.bytesize <= 8192)
assert_equal(true, output.end_with?("[output truncated]\n"))

puts 'su_draw tests passed'
