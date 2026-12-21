# frozen_string_literal: true

require 'ripper'

module JGSketchUp
  module Drawing
    class Error < StandardError; end

    def self.run(entities, code)
      Interpreter.new(entities).run(code)
    end

    # Ripper only parses the source. The interpreter supplies every operation and
    # keeps SketchUp objects behind typed handles rooted in the new drawing group.
    class Interpreter
      MAX_SCRIPT_BYTES = 180_000
      MAX_OUTPUT_BYTES = 8192
      MAX_STRING_BYTES = 4096
      MAX_ARRAY_SIZE = 4096
      MAX_LOOP_COUNT = 20_000
      MAX_STEPS = 500_000
      MAX_SECONDS = 15
      MAX_DEPTH = 96
      MAX_GROUP_DEPTH = 24
      MAX_GEOMETRY = 25_000
      MAX_NUMBER = 1_000_000_000_000
      MAX_COORDINATE = 10_000_000
      MAX_FACE_POINTS = 256
      OUTPUT_TRUNCATED = "\n[output truncated]\n"
      NO_RECEIVER = Object.new.freeze

      Handle = Struct.new(:kind, :value, :depth, :owner)

      class Parser < Ripper::SexpBuilderPP
        def on_parse_error(message)
          raise Error, "line #{lineno}: #{message}"
        end
      end

      class Scope
        def initialize(locals = {}, parent = nil)
          @locals = locals
          @parent = parent
        end

        def lookup(name)
          return @locals[name] if @locals.key?(name)
          return @parent.lookup(name) if @parent

          raise Error, "unknown local variable #{name}"
        end

        def assign(name, value)
          if @parent && !@locals.key?(name) && @parent.defined?(name)
            @parent.assign(name, value)
          else
            @locals[name] = value
          end
        end

        def defined?(name)
          @locals.key?(name) || (@parent && @parent.defined?(name))
        end
      end

      def initialize(entities)
        @scope = Scope.new('entities' => Handle.new(:entities, entities, 0, Object.new))
        @functions = {}
        @steps = 0
        @depth = 0
        @geometry = 0
        @output = +''
        @output_truncated = false
        @deadline = Process.clock_gettime(Process::CLOCK_MONOTONIC) + MAX_SECONDS
        @line = 1
      end

      def run(code)
        unless code.is_a?(String) && code.bytesize.between?(1, MAX_SCRIPT_BYTES)
          raise Error, "line 1: code must contain 1 to #{MAX_SCRIPT_BYTES} UTF-8 bytes"
        end

        source = code.dup.force_encoding(Encoding::UTF_8)
        raise Error, 'line 1: code must be valid UTF-8' unless source.valid_encoding?

        tree = Parser.new(source).parse
        raise Error, 'line 1: invalid Ruby syntax' unless tree

        # Store each node's first source token without repeatedly traversing its
        # descendants during loops. Use an explicit stack even before evaluation.
        @lines = {}.compare_by_identity
        nodes = [tree]
        ordered = []
        until nodes.empty?
          node = nodes.pop
          ordered << node
          check_time if (ordered.length & 127).zero?
          node.each { |child| nodes << child if child.is_a?(Array) && !child.empty? }
        end
        ordered.reverse_each.with_index do |node, index|
          check_time if (index & 127).zero?
          if node[0].is_a?(Symbol) && node[0].to_s.start_with?('@')
            @lines[node] = node[2][0]
          else
            @lines[node] = node.filter_map { |child| @lines[child] if child.is_a?(Array) }.min
          end
        end

        evaluate(tree, @scope)
        check_time
        @output
      rescue SystemStackError
        raise Error, "line #{@line}: Ruby expression nesting is too deep"
      rescue StandardError => e
        raise if e.is_a?(Error) && e.message.start_with?('line ')

        raise Error, "line #{@line}: #{e.message}"
      end

      private

      def check_time
        if Process.clock_gettime(Process::CLOCK_MONOTONIC) > @deadline
          raise Error, "time limit exceeded (#{MAX_SECONDS} seconds)"
        end
      end

      def tick
        @steps += 1
        raise Error, "step limit exceeded (#{MAX_STEPS} steps)" if @steps > MAX_STEPS

        check_time if (@steps & 127).zero?
      end

      def evaluate(node, scope)
        return if node.nil?

        previous_line = @line
        @line = @lines[node] || @line
        @depth += 1
        tick
        raise Error, 'expression or call nesting is too deep' if @depth > MAX_DEPTH

        case node[0]
        when :program, :paren
          statements(node[1], scope)
        when :bodystmt
          raise Error, 'rescue, else and ensure in function bodies are unavailable' if node[2] || node[3] || node[4]

          statements(node[1], scope)
        when :void_stmt
          nil
        when :@int, :@float
          parse_number(node)
        when :var_ref
          variable(node[1], scope)
        when :const_path_ref
          namespace = evaluate(node[1], scope)
          if namespace.is_a?(Handle) && namespace.kind == :math && node[2][1] == 'PI'
            Math::PI
          else
            raise Error, 'unsupported constant path'
          end
        when :assign
          assign(node[1], evaluate(node[2], scope), scope)
        when :opassign
          compound_assign(node, scope)
        when :array
          array_size!(node[1]&.length || 0)
          (node[1] || []).map { |item| evaluate(item, scope) }
        when :aref
          value = evaluate(node[1], scope)
          args = arguments(node[2], scope)
          arity!(args, 1)
          raise Error, 'array indexing requires an array and integer' unless value.is_a?(Array) && args[0].is_a?(Integer)

          value[args[0]]
        when :string_literal
          string_literal(node[1], scope)
        when :binary
          left = evaluate(node[1], scope)
          case node[2]
          when :'&&', :and then left && evaluate(node[3], scope)
          when :'||', :or then left || evaluate(node[3], scope)
          else binary(left, node[2], evaluate(node[3], scope))
          end
        when :unary
          value = evaluate(node[2], scope)
          case node[1]
          when :!, :not then !value
          when :-@ then -number!(value)
          when :+@ then number!(value)
          else raise Error, "unsupported unary operator #{node[1]}"
          end
        when :if, :elsif, :unless
          predicate = evaluate(node[1], scope)
          predicate = !predicate if node[0] == :unless
          predicate ? statements(node[2], scope) : evaluate(node[3], scope)
        when :else
          statements(node[1], scope)
        when :if_mod, :unless_mod
          predicate = evaluate(node[1], scope)
          predicate = !predicate if node[0] == :unless_mod
          evaluate(node[2], scope) if predicate
        when :ifop
          evaluate(evaluate(node[1], scope) ? node[2] : node[3], scope)
        when :while, :until, :while_mod, :until_mod
          loop_statement(node, scope)
        when :dot2, :dot3
          first = evaluate(node[1], scope)
          last = evaluate(node[2], scope)
          unless first.is_a?(Integer) && last.is_a?(Integer)
            raise Error, 'ranges require two integer endpoints'
          end

          Range.new(first, last, node[0] == :dot3)
        when :vcall
          name = identifier(node[1])
          scope.defined?(name) ? scope.lookup(name) : dispatch(NO_RECEIVER, name, [])
        when :fcall, :call, :command, :command_call, :method_add_arg
          receiver, name, args = call_parts(node, scope)
          dispatch(receiver, name, args)
        when :method_add_block
          receiver, name, args = call_parts(node[1], scope)
          loop_block(receiver, name, args, node[2], scope)
        when :def
          define_function(node)
        when :return0, :return
          args = node[0] == :return0 ? [] : arguments(node[1], scope)
          arity!(args, 0, 1)
          throw(:drawing_return, args[0])
        when :break, :next
          arity!(arguments(node[1], scope), 0)
          throw(node[0] == :break ? :drawing_break : :drawing_next)
        else
          raise Error, "unsupported Ruby syntax #{node[0]}"
        end
      rescue UncaughtThrowError => e
        raise Error, "line #{@line}: #{e.tag.to_s.delete_prefix('drawing_')} used outside its body"
      rescue StandardError => e
        raise if e.is_a?(Error) && e.message.start_with?('line ')

        raise Error, "line #{@line}: #{e.message}"
      ensure
        if previous_line
          @line = previous_line
          @depth -= 1
        end
      end

      def statements(nodes, scope)
        result = nil
        (nodes || []).each { |node| result = evaluate(node, scope) }
        result
      end

      def parse_number(node)
        token = node[1]
        raise Error, 'numeric literal is too long' if token.bytesize > 40

        number!(node[0] == :@int ? Integer(token, 0) : Float(token))
      end

      def variable(token, scope)
        case token[0]
        when :@ident then scope.lookup(token[1])
        when :@const
          case token[1]
          when 'Math' then Handle.new(:math)
          when 'PI' then Math::PI
          when 'ORIGIN' then build_coordinates(:point, [0, 0, 0])
          when 'X_AXIS' then build_coordinates(:vector, [1, 0, 0])
          when 'Y_AXIS' then build_coordinates(:vector, [0, 1, 0])
          when 'Z_AXIS' then build_coordinates(:vector, [0, 0, 1])
          else raise Error, "unknown constant #{token[1]}"
          end
        when :@kw
          case token[1]
          when 'true' then true
          when 'false' then false
          when 'nil' then nil
          else raise Error, "unsupported keyword #{token[1]}"
          end
        else
          raise Error, 'only local variables are available'
        end
      end

      def assign(target, value, scope)
        case target[0]
        when :var_field
          raise Error, 'only local variables can be assigned' unless target[1][0] == :@ident

          scope.assign(target[1][1], value)
        when :field
          receiver = evaluate(target[1], scope)
          object_call(receiver, "#{method_name(target[2], target[3])}=", [value])
        else
          raise Error, 'unsupported assignment target'
        end
        value
      end

      def compound_assign(node, scope)
        target = node[1]
        unless target[0] == :var_field && target[1][0] == :@ident
          raise Error, 'compound assignment requires a local variable'
        end

        value = scope.lookup(target[1][1])
        value = case node[2][1]
                when '&&=' then value && evaluate(node[3], scope)
                when '||=' then value || evaluate(node[3], scope)
                when '+=', '-=', '*=', '/=', '%=', '**='
                  binary(value, node[2][1].delete_suffix('=').to_sym, evaluate(node[3], scope))
                else raise Error, 'unsupported compound assignment operator'
                end
        assign(target, value, scope)
      end

      def string_literal(contents, scope)
        return +'' unless contents

        raise Error, 'unsupported string syntax' unless contents[0] == :string_content

        result = +''
        contents.drop(1).each do |part|
          tick
          fragment = case part[0]
                     when :@tstring_content
                       value = part[1].dup.force_encoding(Encoding::UTF_8)
                       raise Error, 'string must be valid UTF-8' unless value.valid_encoding?

                       value.gsub(/\\([\\"'nrt])/) do
                         { 'n' => "\n", 'r' => "\r", 't' => "\t" }.fetch(Regexp.last_match(1), Regexp.last_match(1))
                       end
                     when :string_embexpr then display(statements(part[1], scope))
                     else raise Error, 'unsupported string interpolation'
                     end
          raise Error, "string exceeds #{MAX_STRING_BYTES} bytes" if result.bytesize + fragment.bytesize > MAX_STRING_BYTES

          result << fragment
        end
        result
      end

      def call_parts(node, scope)
        case node[0]
        when :fcall, :vcall then [NO_RECEIVER, identifier(node[1]), []]
        when :call then [evaluate(node[1], scope), method_name(node[2], node[3]), []]
        when :command then [NO_RECEIVER, identifier(node[1]), arguments(node[2], scope)]
        when :command_call
          [evaluate(node[1], scope), method_name(node[2], node[3]), arguments(node[4], scope)]
        when :method_add_arg
          receiver, name, args = call_parts(node[1], scope)
          raise Error, 'unsupported argument syntax' unless args.empty?

          [receiver, name, arguments(node[2], scope)]
        else raise Error, 'unsupported call syntax'
        end
      end

      def identifier(token)
        raise Error, 'expected a plain identifier' unless token.is_a?(Array) && token[0] == :@ident

        token[1]
      end

      def method_name(operator, token)
        unless operator[0] == :@period || operator == :'::' || operator[1] == '::'
          raise Error, 'unsupported method access'
        end

        identifier(token)
      end

      def arguments(node, scope)
        node = node[1] if node && node[0] == :arg_paren
        return [] if node.nil? || node == []

        if node[0] == :args_add_block && node[2] == false
          node = node[1]
        end
        unless node.is_a?(Array) && (node.empty? || node[0].is_a?(Array))
          raise Error, 'arguments must be explicit values'
        end

        array_size!(node.length)
        node.map { |item| evaluate(item, scope) }
      end

      def arity!(args, min, max = min)
        return if args.length.between?(min, max)

        expected = min == max ? min.to_s : "#{min} to #{max}"
        raise Error, "expected #{expected} arguments, received #{args.length}"
      end

      def array_size!(size)
        raise Error, "array exceeds #{MAX_ARRAY_SIZE} elements" if size > MAX_ARRAY_SIZE
      end

      def number!(value)
        if !(value.is_a?(Integer) || value.is_a?(Float)) || !value.finite? || value.abs > MAX_NUMBER
          raise Error, "expected a finite number from -#{MAX_NUMBER} to #{MAX_NUMBER}"
        end

        value
      end

      def binary(left, operator, right)
        case operator
        when :==, :!=
          equal = left.is_a?(Array) || left.is_a?(Handle) ? left.equal?(right) : left == right
          return operator == :== ? equal : !equal
        when :<<
          raise Error, '<< requires an array' unless left.is_a?(Array)

          array_size!(left.length + 1)
          return left << right
        when :+
          if left.is_a?(String) && right.is_a?(String)
            raise Error, "string exceeds #{MAX_STRING_BYTES} bytes" if left.bytesize + right.bytesize > MAX_STRING_BYTES

            return left + right
          end
        end

        return geometry_operator(left, operator, right) if left.is_a?(Handle)

        a = number!(left)
        b = number!(right)
        case operator
        when :< then return a < b
        when :<= then return a <= b
        when :> then return a > b
        when :>= then return a >= b
        end
        value = case operator
                when :+ then a + b
                when :- then a - b
                when :* then a * b
                when :/ then a / b
                when :% then a % b
                when :**
                  raise Error, 'exponent must be between -32 and 32' if b.abs > 32

                  a**b
                else raise Error, "unsupported binary operator #{operator}"
                end
        number!(value)
      end

      def loop_statement(node, scope)
        condition, body = node[1], node[2]
        invert = node[0] == :until || node[0] == :until_mod
        modifier = node[0] == :while_mod || node[0] == :until_mod
        count = 0
        catch(:drawing_break) do
          loop do
            break unless !!evaluate(condition, scope) != invert

            count += 1
            raise Error, "loop exceeds #{MAX_LOOP_COUNT} iterations" if count > MAX_LOOP_COUNT

            tick
            catch(:drawing_next) { modifier ? evaluate(body, scope) : statements(body, scope) }
          end
        end
        nil
      end

      def loop_block(receiver, name, args, block, scope)
        arity!(args, 0)
        unless block[0] == :do_block || block[0] == :brace_block
          raise Error, 'unsupported block syntax'
        end

        index_mode = name == 'each_with_index'
        enumerable = if receiver.is_a?(Integer) && name == 'times'
                       0...[receiver, 0].max
                     elsif (receiver.is_a?(Array) || receiver.is_a?(Range)) &&
                           (name == 'each' || name == 'map' || index_mode)
                       receiver.is_a?(Array) ? receiver.dup : receiver
                     else
                       raise Error, "unsupported block method #{name}"
                     end
        raise Error, "loop exceeds #{MAX_LOOP_COUNT} iterations" if enumerable.size > MAX_LOOP_COUNT

        mapping = name == 'map'
        array_size!(enumerable.size) if mapping
        result = [] if mapping
        parameter_node = block[1]
        if parameter_node && (parameter_node[0] != :block_var || parameter_node[2])
          raise Error, 'blocks require plain positional parameters'
        end

        names = parameter_names(parameter_node && parameter_node[1])
        arity!(names, 0, index_mode ? 2 : 1)
        catch(:drawing_break) do
          enumerable.each_with_index do |value, index|
            tick
            locals = names.zip([value, index]).to_h
            block_scope = Scope.new(locals, scope)
            item = catch(:drawing_next) do
              block[0] == :do_block ? evaluate(block[2], block_scope) : statements(block[2], block_scope)
            end
            result << item if mapping
          end
        end
        mapping ? result : receiver
      end

      def parameter_names(node)
        return [] unless node

        node = node[1] if node[0] == :paren
        unless node[0] == :params && node.drop(2).none?
          raise Error, 'only plain positional parameters are available'
        end

        names = (node[1] || []).map { |token| identifier(token) }
        arity!(names, 0, 16)
        names
      end

      def define_function(node)
        name = identifier(node[1])
        @functions[name] = [parameter_names(node[2]), node[3]]
        nil
      end

      def dispatch(receiver, name, args)
        # A receiver can be nil, so dotted calls must never fall back to globals.
        return object_call(receiver, name, args) unless receiver.equal?(NO_RECEIVER)

        definition = @functions[name]
        if definition
          names, body = definition
          arity!(args, names.length)
          scope = Scope.new(names.zip(args).to_h)
          escaped = true
          result = catch(:drawing_break) do
            catch(:drawing_next) do
              value = catch(:drawing_return) { evaluate(body, scope) }
              escaped = false
              value
            end
          end
          raise Error, 'break or next cannot leave a function body' if escaped

          return result
        end

        global_call(name, args)
      end

      def global_call(name, args)
        case name
        when 'puts'
          append_output('') if args.empty?
          args.each { |arg| append_output(display(arg)) }
          nil
        when 'point', 'vector'
          arity!(args, 3)
          build_coordinates(name == 'point' ? :point : :vector, args)
        when 'rgb'
          arity!(args, 3)
          unless args.all? { |value| value.is_a?(Integer) && value.between?(0, 255) }
            raise Error, 'rgb requires three integers from 0 to 255'
          end

          Handle.new(:color, Sketchup::Color.new(*args))
        when 'translation', 'rotation', 'scaling'
          transformation(name, args)
        when 'mm', 'cm', 'm', 'inches', 'degrees', 'radians'
          arity!(args, 1)
          unit(name, args[0])
        else
          math_call(name, args)
        end
      end

      def math_call(name, args)
        result = case name
                 when 'pi', 'PI'
                   arity!(args, 0)
                   Math::PI
                 when 'min', 'max'
                   arity!(args, 1, MAX_ARRAY_SIZE)
                   values = args.map { |arg| number!(arg) }
                   name == 'min' ? values.min : values.max
                 when 'atan2', 'hypot'
                   arity!(args, 2)
                   y, x = args.map { |arg| number!(arg) }
                   name == 'atan2' ? Math.atan2(y, x) : Math.hypot(y, x)
                 when 'sin', 'cos', 'tan', 'sqrt', 'asin', 'acos', 'atan', 'abs'
                   arity!(args, 1)
                   value = number!(args[0])
                   case name
                   when 'sin' then Math.sin(value)
                   when 'cos' then Math.cos(value)
                   when 'tan' then Math.tan(value)
                   when 'sqrt' then Math.sqrt(value)
                   when 'asin' then Math.asin(value)
                   when 'acos' then Math.acos(value)
                   when 'atan' then Math.atan(value)
                   when 'abs' then value.abs
                   end
                 else
                   raise Error, "unknown drawing function #{name}"
                 end
        number!(result)
      end

      def unit(name, value)
        value = number!(value)
        number!(case name
                when 'mm' then value / 25.4
                when 'cm' then value / 2.54
                when 'm' then value / 0.0254
                when 'degrees' then value * Math::PI / 180.0
                when 'inches', 'radians' then value
                end)
      end

      def object_call(receiver, name, args)
        case receiver
        when Handle
          case receiver.kind
          when :math then math_call(name, args)
          when :entities then add_geometry(receiver, name, args)
          when :group, :face, :edge then edit_geometry(receiver, name, args)
          when :point, :vector then coordinate_call(receiver, name, args)
          else raise Error, "unsupported method #{name} for #{receiver.kind}"
          end
        when Array
          arity!(args, 0)
          case name
          when 'size', 'length' then receiver.length
          when 'empty?' then receiver.empty?
          when 'first' then receiver.first
          when 'last' then receiver.last
          else raise Error, "unsupported array method #{name}"
          end
        when Integer, Float
          arity!(args, 0)
          case name
          when 'mm', 'cm', 'm', 'inches', 'degrees', 'radians' then unit(name, receiver)
          when 'abs' then receiver.abs
          when 'floor' then receiver.floor
          when 'ceil' then receiver.ceil
          when 'round' then receiver.round
          when 'to_f' then receiver.to_f
          when 'to_i' then receiver.to_i
          else raise Error, "unsupported numeric method #{name}"
          end
        else
          raise Error, "unsupported method #{name} for this value"
        end
      end

      def display(value)
        case value
        when String then value
        when Integer, Float, TrueClass, FalseClass then value.to_s
        when NilClass then ''
        when Array then "array(#{value.length})"
        when Range then value.to_s
        when Handle
          return value.kind.to_s unless value.kind == :point || value.kind == :vector

          coordinates = [value.value.x.to_f, value.value.y.to_f, value.value.z.to_f]
          "#{value.kind}(#{coordinates.join(', ')})"
        else raise Error, 'unsupported output value'
        end
      end

      def append_output(text)
        return if @output_truncated

        line = text.end_with?("\n") ? text : "#{text}\n"
        if @output.bytesize + line.bytesize <= MAX_OUTPUT_BYTES
          @output << line
          return
        end

        @output << line
        @output = @output.byteslice(0, MAX_OUTPUT_BYTES - OUTPUT_TRUNCATED.bytesize).scrub('')
        @output << OUTPUT_TRUNCATED
        @output_truncated = true
      end

      def bounded_coordinate(value)
        number!(value)
        raise Error, "dimension exceeds #{MAX_COORDINATE} inches" if value.abs > MAX_COORDINATE

        value
      end

      def build_coordinates(kind, values)
        arity!(values, 3)
        values = values.map { |value| bounded_coordinate(value) }
        object = kind == :point ? Geom::Point3d.new(*values) : Geom::Vector3d.new(*values)
        Handle.new(kind, object)
      end

      def coordinates(value, kind)
        return build_coordinates(kind, value).value if value.is_a?(Array)
        return value.value if value.is_a?(Handle) && value.kind == kind

        raise Error, "expected a #{kind} or an array of three coordinates"
      end

      def coordinate_call(receiver, name, args)
        arity!(args, 0)
        case name
        when 'x' then receiver.value.x.to_f
        when 'y' then receiver.value.y.to_f
        when 'z' then receiver.value.z.to_f
        else raise Error, "unsupported #{receiver.kind} method #{name}"
        end
      end

      def transformation(name, args)
        value = case name
                when 'translation'
                  arity!(args, 1)
                  Geom::Transformation.translation(coordinates(args[0], :vector))
                when 'rotation'
                  arity!(args, 3)
                  angle = number!(args[2])
                  Geom::Transformation.rotation(coordinates(args[0], :point), coordinates(args[1], :vector), angle)
                when 'scaling'
                  scale = args.dup
                  if scale.length == 2 || scale.length == 4
                    center = coordinates(scale.shift, :point)
                  end
                  unless scale.length == 1 || scale.length == 3
                    raise Error, 'scaling requires one or three factors and an optional center'
                  end

                  scale.each do |factor|
                    number!(factor)
                    raise Error, 'scale factors must have magnitude from 0.000001 to 1000000' unless factor.abs.between?(0.000001, 1_000_000)
                  end
                  center ? Geom::Transformation.scaling(center, *scale) : Geom::Transformation.scaling(*scale)
                end
        checked_transform(value)
      end

      def checked_transform(value)
        value.to_a.each { |coefficient| bounded_coordinate(coefficient) }
        Handle.new(:transform, value)
      end

      def geometry_operator(left, operator, right)
        if left.kind == :transform && operator == :* && right.is_a?(Handle)
          case right.kind
          when :transform
            return checked_transform(left.value * right.value)
          when :point, :vector
            value = left.value * right.value
            [value.x, value.y, value.z].each { |coordinate| bounded_coordinate(coordinate.to_f) }
            return Handle.new(right.kind, value)
          end
        end

        raise Error, "unsupported operator #{operator} for #{left.kind}"
      end

      def geometry_budget!(count)
        check_time
        @geometry += count
        raise Error, "geometry exceeds #{MAX_GEOMETRY} drawing units" if @geometry > MAX_GEOMETRY
      end

      def path_points(args, min)
        # SketchUp accepts both add_face([points]) and add_face(p1, p2, ...).
        args = args[0] if args.length == 1 && args[0].is_a?(Array)
        arity!(args, min, MAX_FACE_POINTS)
        args.map { |point| coordinates(point, :point) }
      end

      def add_geometry(receiver, name, args)
        entities = receiver.value
        result = case name
                 when 'add_group'
                   arity!(args, 0)
                   raise Error, "group nesting exceeds #{MAX_GROUP_DEPTH}" if receiver.depth >= MAX_GROUP_DEPTH

                   geometry_budget!(1)
                   group = entities.add_group
                   raise Error, 'SketchUp could not add the group' unless group

                   Handle.new(:group, group, receiver.depth + 1, Object.new)
                 when 'add_face'
                   values = args.length == 1 && args[0].is_a?(Array) ? args[0] : args
                   arity!(values, 3, MAX_FACE_POINTS)
                   if values[0].is_a?(Handle) && values[0].kind == :edge
                     unless values.all? { |edge| edge.is_a?(Handle) && edge.kind == :edge && edge.owner.equal?(receiver.owner) }
                       raise Error, 'face edges must belong to the same drawing group'
                     end

                     boundary = values.map(&:value)
                   else
                     boundary = values.map { |point| coordinates(point, :point) }
                   end
                   geometry_budget!(boundary.length)
                   face = entities.add_face(boundary)
                   raise Error, 'SketchUp could not create the face; check planarity and distinct points' unless face

                   Handle.new(:face, face, nil, receiver.owner)
                 when 'add_line'
                   arity!(args, 2)
                   points = args.map { |point| coordinates(point, :point) }
                   geometry_budget!(1)
                   edge = entities.add_line(*points)
                   raise Error, 'SketchUp could not create the line; check distinct endpoints' unless edge

                   Handle.new(:edge, edge, nil, receiver.owner)
                 when 'add_edges', 'add_curve'
                   points = path_points(args, 2)
                   geometry_budget!(points.length)
                   edges = name == 'add_edges' ? entities.add_edges(points) : entities.add_curve(points)
                   edge_handles(edges, receiver.owner)
                 when 'add_circle'
                   arity!(args, 3, 4)
                   center = coordinates(args[0], :point)
                   normal = coordinates(args[1], :vector)
                   radius = positive_radius(args[2])
                   segments = segment_count(args.fetch(3, 24), 3)
                   geometry_budget!(segments)
                   edge_handles(entities.add_circle(center, normal, radius, segments), receiver.owner)
                 when 'add_arc'
                   arity!(args, 6, 7)
                   center = coordinates(args[0], :point)
                   x_axis = coordinates(args[1], :vector)
                   normal = coordinates(args[2], :vector)
                   radius = positive_radius(args[3])
                   start_angle = number!(args[4])
                   end_angle = number!(args[5])
                   segments = segment_count(args.fetch(6, 12), 2)
                   geometry_budget!(segments)
                   edge_handles(entities.add_arc(center, x_axis, normal, radius, start_angle, end_angle, segments), receiver.owner)
                 else
                   raise Error, "unsupported entities method #{name}"
                 end
        check_time
        result
      end

      def positive_radius(value)
        raise Error, 'radius must be positive' unless bounded_coordinate(value).positive?

        value
      end

      def segment_count(value, min)
        unless value.is_a?(Integer) && value.between?(min, MAX_FACE_POINTS)
          raise Error, "segments must be an integer from #{min} to #{MAX_FACE_POINTS}"
        end

        value
      end

      def edge_handles(edges, owner)
        raise Error, 'SketchUp could not create any edges' if !edges || edges.empty?

        array_size!(edges.length)
        edges.map { |edge| Handle.new(:edge, edge, nil, owner) }
      end

      def edit_geometry(receiver, name, args)
        object = receiver.value
        case name
        when 'entities'
          if receiver.kind == :group
            arity!(args, 0)
            return Handle.new(:entities, object.entities, receiver.depth, receiver.owner)
          end
        when 'name='
          if receiver.kind == :group
            arity!(args, 1)
            raise Error, 'group name must be a string of up to 200 bytes' unless args[0].is_a?(String) && args[0].bytesize <= 200

            return object.name = args[0]
          end
        when 'transform!', 'transformation='
          if receiver.kind == :group
            arity!(args, 1)
            transform = args[0]
            raise Error, 'expected a drawing transformation' unless transform.is_a?(Handle) && transform.kind == :transform

            check_time
            if name == 'transform!'
              checked_transform(transform.value * object.transformation)
              object.transform!(transform.value)
            else
              object.transformation = transform.value
            end
            check_time
            return receiver
          end
        when 'material=', 'back_material='
          if receiver.kind == :face || (receiver.kind == :group && name == 'material=')
            arity!(args, 1)
            color = args[0]
            raise Error, 'expected a color from rgb' unless color.is_a?(Handle) && color.kind == :color

            if name == 'material='
              object.material = color.value
            else
              object.back_material = color.value
            end
            return color
          end
        when 'pushpull'
          if receiver.kind == :face
            arity!(args, 1, 2)
            distance = bounded_coordinate(args[0])
            copy = args.fetch(1, false)
            boolean!(copy)
            raise Error, 'pushpull distance must be nonzero' if distance.zero?

            geometry_budget!(object.edges.length * 3)
            object.pushpull(distance, copy)
            check_time
            return receiver
          end
        when 'followme'
          if receiver.kind == :face
            arity!(args, 1)
            path = args[0]
            raise Error, 'followme requires a non-empty array of edges' unless path.is_a?(Array) && !path.empty?

            edges = path.map do |item|
              unless item.is_a?(Handle) && item.kind == :edge && item.owner.equal?(receiver.owner)
                raise Error, 'followme path items must be edges from the same group'
              end

              item.value
            end
            geometry_budget!(object.edges.length * edges.length * 2)
            check_time
            object.followme(edges)
            check_time
            return receiver
          end
        when 'reverse!'
          if receiver.kind == :face
            arity!(args, 0)
            object.reverse!
            return receiver
          end
        when 'edges'
          if receiver.kind == :face
            arity!(args, 0)
            return edge_handles(object.edges, receiver.owner)
          end
        when 'start_point', 'end_point'
          if receiver.kind == :edge
            arity!(args, 0)
            vertex = name == 'start_point' ? object.start : object.end
            return Handle.new(:point, vertex.position)
          end
        when 'soft=', 'smooth=', 'hidden='
          if receiver.kind == :edge
            arity!(args, 1)
            flag = boolean!(args[0])
            case name
            when 'soft=' then object.soft = flag
            when 'smooth=' then object.smooth = flag
            when 'hidden=' then object.hidden = flag
            end
            return flag
          end
        end
        raise Error, "unsupported #{receiver.kind} method #{name}"
      end

      def boolean!(value)
        return value if value.equal?(true) || value.equal?(false)

        raise Error, 'expected true or false'
      end
    end

    private_constant :Interpreter
  end
end
